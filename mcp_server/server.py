"""MatNexus MCP 서버 — **AI 가 물성 데이터를 직접 묻는다** (계획: docs/[완료] MCP 서버.md).

설계는 참고 구현 둘의 좋은 쪽을 각각 받았다:

    ReportArchive   뼈대·인증·운영 — PAT 를 그대로 나르고, 판정은 백엔드가 한다
    MaterialTwin    도구 설계·응답 — 값마다 근거(출처·등급·표지)가 함께 나간다

## 이 서버는 권한을 판정하지 않는다

받은 `Authorization` 헤더를 백엔드로 넘기기만 한다. **만능 토큰을 두지 않는다** —
서버가 자기 자격으로 부르면 그 순간 모든 사용자가 같은 권한을 갖는다. 부서
가시성·편집 권한은 지금 있는 코드가 판정한다(규칙이 두 벌이 되면
갈라지고, 갈라진 쪽이 MCP 면 그것은 권한 우회다).

## 얇은 프록시다 — DB 를 직접 안 읽는다

`httpx` 로 백엔드 REST 를 부른다. MaterialTwin 은 DB 를 직접 읽었지만 그쪽은
인증이 없었다. 필요한 계산이 생기면 **백엔드에 엔드포인트를 만든다.**

## 안내는 서버가 들고 매 호출 읽는다

`guide/GUIDE.md`. 클라이언트 쪽에 복사해 두면 **고쳐도 옛 사본을 쓰는 사람에게는
전달되지 않는다**(ReportArchive 실측). 파일만 고치면 재시작 없이 반영된다.
"""

from __future__ import annotations

import base64
import binascii
import contextvars
import functools
import io
import json
import os
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

# 같은 폴더 — 판단만 떼어 둔 순수 함수들(시험이 부를 수 있게).
import catalog_rows
import declared_points
import lab_choice
import retry_plan
import term_gate
import usage_report
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

def _load_env_defaults() -> None:
    """`backend/.env` 의 값을 **환경변수가 비어 있을 때만** 채운다.

    창으로 띄울 때는 `run_mcp.ps1` 이 .env 를 읽어 `MATNEXUS_*` 를 준다. 서비스로 띄우면
    (service.ps1, 2026-09-15) 그 스크립트를 안 거치므로 여기서 같은 일을 한다 — 등록할 때
    값을 박아 두면 .env 를 고쳐도 서비스는 옛 포트를 본다. 이미 있는 환경변수가 이긴다.

        PORT               → MATNEXUS_API_BASE  (http://127.0.0.1:<PORT>/api)
        MCP_PORT           → MATNEXUS_MCP_PORT
        MCP_HOST           → MATNEXUS_MCP_HOST
        MCP_ALLOWED_HOSTS  → MATNEXUS_MCP_ALLOWED_HOSTS
        MCP_FILE_DIRS      → MATNEXUS_MCP_FILE_DIRS   (경로 인자로 읽어도 되는 폴더, 2026-11-28)
    """
    env_file = Path(__file__).resolve().parent.parent / "backend" / ".env"
    if not env_file.exists():
        return
    values: dict[str, str] = {}
    for raw in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    if "MATNEXUS_API_BASE" not in os.environ and values.get("PORT"):
        os.environ["MATNEXUS_API_BASE"] = f"http://127.0.0.1:{values['PORT']}/api"
    for source, target in (
        ("MCP_PORT", "MATNEXUS_MCP_PORT"),
        ("MCP_HOST", "MATNEXUS_MCP_HOST"),
        ("MCP_ALLOWED_HOSTS", "MATNEXUS_MCP_ALLOWED_HOSTS"),
        ("MCP_FILE_DIRS", "MATNEXUS_MCP_FILE_DIRS"),
    ):
        if target not in os.environ and values.get(source):
            os.environ[target] = values[source]


_load_env_defaults()

#: 백엔드 API. 같은 기계에서 도는 것이 기본이다.
API_BASE = os.environ.get("MATNEXUS_API_BASE", "http://127.0.0.1:8010/api").rstrip("/")

#: 한 번에 돌려주는 목록의 상한. **도구가 스스로 막는다**(MaterialTwin 교훈:
#: 상한이 없으면 한 번의 호출이 수십만 자가 되어 대화가 끊긴다).
MAX_LIMIT = 50

#: 덱 도구의 단위계 기본값. **SI 가 아니다.** 안 고르면 SI 로 나가던 판에서, AI 가
#: 잊으면 mm 계 모델에 SI 덱이 들어가 오류 없이 1000배 틀렸다 — 판재 CAE 의 관행인
#: mm·N·tonne 을 기본으로 두고, 다른 계는 사용자에게 확인해 넘긴다(2026-09-12).
DEFAULT_DECK_UNITS = "mm_n_tonne"

GUIDE_PATH = Path(__file__).parent / "guide" / "GUIDE.md"

mcp = MCPServer(
    name="matnexus",
    # **답할 때의 단위는 여기 적는다**(2026-09-24). 안내(GUIDE)의 「units」 절에만 두었더니,
    # 그 절을 안 부른 AI 점검 세션이 단위를 안 말한 물음에 SI 로만 답했다 — 늘 실리는
    # 자리는 이 문장뿐이다.
    instructions=(
        "MatNexus 재료 물성 플랫폼. 값에는 언제나 출처(origin·source·quality_tier)가"
        " 함께 오고, 도구가 주고받는 숫자는 전부 SI 다. 사람에게 답할 때 단위를 따로"
        " 말하지 않았으면 mm·N·tonne(해석의 관행)으로 답하고 SI 값을 괄호에 함께 적는다 —"
        " 환산은 convert_unit 에 시킨다. 먼저 get_guide() 를 읽어라 —"
        " 특히 tier 4(추정)와 synthetic(합성) 값을 실측처럼 옮기지 않는 규약이 있다."
        # **쓰기의 규칙도 늘 실리는 자리에**(2026-11-15). 같은 날 AI 평가 두 번에서 「코멘트 남겨
        # 줘」 · 「채택해 줘」 에 미리보기 직후 확인 없이 실행했다 — 도구마다의 안내는 그 도구를
        # 부른 뒤에야 읽힌다.
        " 쓰기(dry_run 을 받는 도구)는 미리보기를 사람에게 그대로 보이고 「그대로」 라는 답을"
        " 들은 뒤에만 dry_run=False 로 부른다 — 「해 줘」 는 미리보기의 허락이지 실행의 허락이"
        " 아니다. 같은 차례에 미리보기와 실행을 이어 부르지 마라."
    ),
)


# ── 사용 집계 ──────────────────────────────────────────────────────────────────


async def _report_call(ctx: Context, tool: str, ok: bool, elapsed_ms: int) -> None:
    """도구 하나가 끝났다고 백엔드에 알린다 — 「관리 → 사용 현황」 의 MCP 숫자(2026-10-02).

    **그 토큰의 주인 몫으로** 센다(호출자의 Authorization 을 그대로 나른다). 실패는 삼킨다 —
    `usage_report.counted` 가 한 번 더 감싼다.
    """
    headers = _headers(ctx)
    if "Authorization" not in headers:
        return
    async with httpx.AsyncClient(base_url=API_BASE, timeout=3.0) as client:
        await client.post(
            "/usage/mcp-calls",
            json={"tool": tool, "ok": ok, "elapsed_ms": elapsed_ms},
            headers=headers,
        )


_register_tool = mcp.tool

#: 이 도구 호출에서 **이름이 정확히 같지 않은 것으로** 본 대상들 — `_noting` 이 답에 붙인다.
_RESOLVED: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "matnexus_resolved", default=None
)


def _with_resolution(result: Any, notes: list[dict[str, Any]]) -> Any:
    """답에 「무엇을 무엇으로 봤나」 를 붙인다 — `resolved_from`(받은 글자) · `matched`(본 대상).

    여럿이면 목록이다. 도구가 이미 같은 이름의 칸을 쓰면 `resolution` 한 칸에 담는다.
    """
    if not notes or not isinstance(result, dict):
        return result
    one = len(notes) == 1
    said = {
        "resolved_from": notes[0]["resolved_from"] if one else [n["resolved_from"] for n in notes],
        "matched": notes[0]["matched"] if one else [n["matched"] for n in notes],
    }
    if "resolved_from" in result or "matched" in result:
        return {"resolution": said, **result}
    return {**said, **result}


def _noting(fn: Any) -> Any:
    """도구 하나의 호출 동안 이름 해소의 메모를 모았다가 답에 붙인다(2026-11-15 전반 점검).

    해소 함수(`_resolve_material` · `_resolve_run`)는 id 문자열만 돌려주므로 도구마다 답을 고치지
    않고 여기서 한 번에 붙인다 — 새 도구도 빠지지 않는다."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        token = _RESOLVED.set([])
        try:
            result = await fn(*args, **kwargs)
            notes = list(_RESOLVED.get() or [])
        finally:
            _RESOLVED.reset(token)
        return _with_resolution(result, notes)

    return wrapper


def _counted_tool(*args: Any, **kwargs: Any) -> Any:
    """`@mcp.tool()` 과 같되 **도구가 끝날 때마다 센다.** 도구를 하나하나 고치지 않는다 —
    새 도구도 이 데코레이터로 등록되므로 빠지지 않는다. 이름 해소의 메모(`_noting`)도 여기서 단다."""
    register = _register_tool(*args, **kwargs)

    def decorate(fn: Any) -> Any:
        return register(
            usage_report.counted(_noting(fn), _report_call, lambda one: isinstance(one, Context))
        )

    return decorate


mcp.tool = _counted_tool  # type: ignore[method-assign]


# ── 백엔드 호출 ────────────────────────────────────────────────────────────────


def _headers(ctx: Context) -> dict[str, str]:
    """호출자의 자격을 그대로 나른다. **여기서 토큰을 만들지 않는다.**

    `X-Client` 는 감사 표식이지 보안 경계가 아니다 — 백엔드가 「이 변경은 MCP 로
    들어왔다」 를 기록할 수 있게 붙인다.
    """
    got = dict(ctx.headers or {})
    out = {"X-Client": "mcp"}
    for name in ("authorization", "Authorization"):
        if got.get(name):
            out["Authorization"] = got[name]
            break
    return out


async def _get(ctx: Context, path: str, params: dict[str, Any] | None = None) -> Any:
    """GET 하나. 오류는 **한국어 한 줄**로 바꿔 돌려준다.

    예외를 그대로 던지면 대화가 스택트레이스로 끊긴다 — 무엇이 잘못됐는지
    사람에게 옮길 수 있는 문장이어야 한다.
    """
    clean = {key: value for key, value in (params or {}).items() if value is not None}
    try:
        async with httpx.AsyncClient(base_url=API_BASE, timeout=30.0) as client:
            got = await client.get(path, params=clean, headers=_headers(ctx))
    except httpx.RequestError as failed:
        return {"error": f"백엔드에 닿지 못했습니다({API_BASE}): {failed}"}
    if got.status_code == 401:
        return {
            "error": (
                "인증에 실패했습니다. MatNexus 화면의 「내 계정 → 토큰」 에서 발급한"
                " 개인 토큰(mnx_pat_…)을 Authorization 헤더로 등록했는지 확인하세요."
            )
        }
    if got.status_code == 403:
        return {"error": "권한이 없습니다 — 이 자료는 당신 계정으로 볼 수 없습니다."}
    if got.status_code >= 400:
        return _failed(got)
    return got.json()


def _failed(got: httpx.Response) -> dict[str, Any]:
    """오류 봉투를 **자세한 내용까지** 옮긴다.

    처음에는 message 와 code 만 옮겼는데, 그러면 「건너뛴 이유를 보세요」 같은
    안내가 가리키는 곳이 사라진다 — 백엔드는 `details` 에 실어 보내는데 여기서
    버리고 있었다(실측 2026-09-10, `build_deck`).
    """
    try:
        body = got.json()["error"]
    except Exception:
        return {"error": f"요청이 실패했습니다(HTTP {got.status_code})."}
    out: dict[str, Any] = {"error": f"{body.get('message')} ({body.get('code')})"}
    if body.get("details"):
        out["details"] = body["details"]
    return out


def _named(item: dict[str, Any]) -> dict[str, Any]:
    """블록이 든 항목에서 **이름과 단위만.** 설명까지 실으면 응답이 세 배가 된다."""
    return {"key": item.get("key"), "label": item.get("label"), "si_unit": item.get("si_unit")}


def _complete(out: dict[str, Any], *, whole: bool) -> dict[str, Any]:
    """「이게 전부인가」 를 **한 칸으로** — `complete`(2026-09-20).

    기준선에서 두 번 연속 걸린 자리다: 도구가 전부를 줬는데(`omitted: 0` ·
    `shown == total` · 빈 목록) AI 는 「정말 없나」 를 다른 도구로 서너 번 더 확인했다.
    도구마다 「전부다」 를 말하는 낱말이 달라서(`omitted`·`truncated`·`total/shown`·
    `count`) 그중 무엇을 믿어야 하는지 규칙이 없었기 때문이다.

    이제 목록을 주는 도구는 전부 `complete` 를 단다 — 참이면 **이 조건에 맞는 것은
    여기까지가 끝**이다(첫 쪽이면 이것이 전부 · 빈 목록이면 없는 것). 거짓이면 더 있으니
    `next_offset` 이 있으면 그것을 `offset` 으로(`_paged`), 없으면 limit 을 올려 **같은
    도구를** 다시 부른다 — 창을 좁히거나 다른 도구로 가지 않는다(2026-11-14, VOC 42).
    """
    out["complete"] = bool(whole)
    return out


def _paged(out: dict[str, Any], *, start: int, shown: int, total: Any) -> dict[str, Any]:
    """쪽 넘김 — 더 있으면 `next_offset`(그 값을 `offset` 으로 다시 부른다)과 `complete`.

    `limit` 은 도구마다 상한에서 막히므로(대개 `MAX_LIMIT` 50) 올려 부르는 것만으로는 그
    너머에 못 닿는다(VOC 42). 0 쪽에서는 전과 같은 판정이다 — `shown >= total`.
    """
    whole = start + shown >= int(total or 0)
    if not whole and shown:
        out["next_offset"] = start + shown
    return _complete(out, whole=whole)


def _listed(payload: object, key: str) -> dict[str, object]:
    """목록을 dict 로 **감싼다.**

    **감싸지 않으면 그 도구는 통째로 죽는다.** mcp 2.x 는 도구가 돌려준 값을
    함수의 반환 표기(`-> dict[str, Any]`)로 검증하는데, 목록 엔드포인트는 배열을
    준다 — 그러면 pydantic 이 「dict 여야 한다」 로 막고 클라이언트에는
    `Error executing tool …` 만 간다. 무엇이 왜 틀렸는지가 사라진다.

    실측(2026-09-10): 진짜 MCP 클라이언트로 41개를 왕복해 보고서야 드러났다 —
    `get_parameter_sets` · `get_catalog_parameter_sets` · `list_recipes` 셋이
    그렇게 죽어 있었고, HTTP 로 같은 엔드포인트를 부르면 멀쩡했으므로 화면이나
    curl 로는 영영 안 보였다. `tests/architecture/test_mcp_tools.py` 가 이제
    같은 어긋남을 정적으로 막는다.

    오류 봉투(`{"error": …}`)는 이미 dict 이므로 그대로 흘려보낸다.
    """
    if isinstance(payload, dict):
        return payload
    rows = list(payload) if isinstance(payload, list) else []
    # 서버가 상한 없이 통째로 준 목록이다 — 전부다.
    return {key: rows, "count": len(rows), "complete": True}


async def _get_text(ctx: Context, path: str, params: dict[str, Any] | None = None) -> Any:
    """**글자로 오는 응답**을 읽는다 — 덱처럼 JSON 이 아닌 것.

    `_get` 은 무조건 `.json()` 을 부른다. 덱 내보내기는 `text/plain` 이라 거기서
    JSONDecodeError 로 터졌다(실측 2026-09-10). 형식에 따라 JSON 이 오기도 하므로
    (`format="json"`) 파싱이 되면 파싱해서 준다.
    """
    clean = {key: value for key, value in (params or {}).items() if value is not None}
    try:
        async with httpx.AsyncClient(base_url=API_BASE, timeout=30.0) as client:
            got = await client.get(path, params=clean, headers=_headers(ctx))
    except httpx.RequestError as failed:
        return {"error": f"백엔드에 닿지 못했습니다({API_BASE}): {failed}"}
    if got.status_code >= 400:
        return _failed(got)
    return got.text


async def _get_bytes(
    ctx: Context, path: str, params: dict[str, Any] | None = None
) -> bytes | dict[str, Any]:
    """**바이트로 오는 응답**(ZIP) — 검증 모델 키트. 오류는 다른 읽기와 같은 봉투다."""
    clean = {key: value for key, value in (params or {}).items() if value is not None}
    try:
        async with httpx.AsyncClient(base_url=API_BASE, timeout=60.0) as client:
            got = await client.get(path, params=clean, headers=_headers(ctx))
    except httpx.RequestError as failed:
        return {"error": f"백엔드에 닿지 못했습니다({API_BASE}): {failed}"}
    if got.status_code >= 400:
        return _failed(got)
    return got.content


async def _send(
    ctx: Context,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    params: dict[str, Any] | None = None,
) -> Any:
    """POST·PATCH 하나. **쓰기는 이 함수만 지난다** — 오류 모양을 한 곳에 둔다.

    `files` 를 주면 multipart 로 보낸다 — 그때 `body` 는 폼 칸(문자열)이다. 시험 파일
    올리기가 이 길을 쓴다. 따로 함수를 두지 않는 이유: 쓰기가 한 함수만 지나야
    `test_mcp_writes_audited` 가 감사 누락을 빠짐없이 본다.

    `params` 는 쿼리 — `_get` 처럼 `None` 인 것은 안 보낸다(처리 미리보기의 `x` · `y` · `stage`).
    **비면 `None` 으로 넘긴다** — httpx 는 빈 dict 를 받으면 경로에 붙여 둔 쿼리
    (`/materials/preview-name?workspace_slug=…`)를 지운다(0.28.1 실측).
    """
    query = {key: value for key, value in (params or {}).items() if value is not None} or None
    try:
        async with httpx.AsyncClient(base_url=API_BASE, timeout=120.0) as client:
            if files is not None:
                got = await client.request(
                    method,
                    path,
                    data=body or {},
                    files=files,
                    params=query,
                    headers=_headers(ctx),
                )
            else:
                got = await client.request(
                    method, path, json=body or {}, params=query, headers=_headers(ctx)
                )
    except httpx.RequestError as failed:
        return {"error": f"백엔드에 닿지 못했습니다({API_BASE}): {failed}"}
    if got.status_code == 401:
        return {"error": "인증에 실패했습니다 — 개인 토큰(mnx_pat_…)을 확인하세요."}
    if got.status_code == 403:
        # **서버가 할 말이 있으면 그것을 옮긴다.** 새 기준정보 값을 막을 때는
        # 비슷한 값 후보가 `details` 에 실려 온다(ADR 0032) — 여기서 한 줄로
        # 뭉개면 AI 는 「권한 없음」 만 보고, 오타를 고칠 기회가 사라진다.
        out = _failed(got)
        if str(out.get("error", "")).startswith("요청이 실패했습니다"):
            return {"error": "권한이 없습니다 — 이 자료는 당신 계정으로 고칠 수 없습니다."}
        return out
    if got.status_code >= 400:
        return _failed(got)
    return got.json() if got.content else {"ok": True}


# ── 값에 근거를 붙인다 (D8) ────────────────────────────────────────────────────


def _density_si(row: dict[str, Any]) -> tuple[Any, Any]:
    """밀도를 **SI(kg/m³)** 로 — (값, 단위).

    재료·시료 API 의 `density` 는 한동안 화면 표시값(tonne/mm3)이라 선언 물성의 SI 와 한
    응답에 섞였다 — 해석 연동 쪽이 「전부 SI」 로 읽을 뻔했다(2026-09-24). 서버가 곁에
    `density_si` 를 뒀다가(v1.257) 같은 날 `density` 자체를 SI 로 바꾸고 걷었다. 여기서는
    **둘 다 읽는다** — `density_si` 가 있으면 그것, 없으면 `density` 와 그 단위(이제 kg/m3).
    **환산을 여기서 하지 않는다**(규칙이 두 벌이 되면 갈라진다) — 단위를 떼지 않는 한
    틀리게 읽히지는 않는다.
    """
    if "density_si" in row:
        return row.get("density_si"), "kg/m3"
    return row.get("density"), row.get("density_unit")


def _declared_value(row: dict[str, Any]) -> dict[str, Any]:
    """선언 물성 한 줄 → **근거가 붙은 값.**

    `origin` 과 `caveat` 를 여기서 만든다 — 백엔드 응답에는 `source` 문자열만
    있고, 그 문자열이 무슨 무게인지는 이 계층이 안다.
    """
    points = row.get("points") or []
    source = str(row.get("source") or "")
    caveats: list[str] = []
    if source == "estimate":
        caveats.append("추정값 — 잰 값이 아니다")
    if source == "millsheet":
        caveats.append("밀시트 — 그 로트의 값이다")
    return {
        "item": row.get("item"),
        # **SI 값만 낸다.** `value` 는 사람이 적은 단위의 숫자라, 함께 주면
        # 어느 쪽이 정본인지 헷갈린다. **그 단위는 반드시 함께 싣는다** — 값만
        # 넘기면 읽는 쪽이 짐작하고, 밀도에서 그것이 10¹² 배로 틀렸다(2026-09-11).
        "si_unit": row.get("si_unit"),
        "values_si": [
            {
                # 조건은 **있는 것만** — 유전율이면 주파수, 열물성이면 온도.
                **{
                    key: one[key]
                    for key in declared_points.POINT_CONDITION_KEYS
                    if one.get(key) is not None
                },
                "value": one.get("value_si"),
            }
            for one in points
        ],
        # 승인된 값이면 카드 칸과 같은 표지(`+approved`) — 출처만으로는 등급을 다시 셀 수 없다.
        # 문헌 카탈로그에서 받아 온 값이면 그 등급(`+catalog1`)도 — 카드 칸의 표지와 같다.
        "origin": (f"declared:{source}" if source else "declared")
        + (f"+catalog{row['catalog']['tier']}" if row.get("catalog") else "")
        + ("+approved" if row.get("approval") else ""),
        # **등급은 서버가 센 것** — 출처와 자료 관리자 승인에서(ADR 0049). 승인은 지금 값에
        # 유효한 것만 온다. 승인은 사람(자료 관리자)이 화면에서 한다 — AI 도구는 없다.
        "quality_tier": row.get("quality_tier"),
        **({"approval": row["approval"]} if row.get("approval") else {}),
        # 선팽창계수 표의 할선 기준 온도 θ₀(K) — 있으면 덱의 ZERO · REFT · TREF 가 된다.
        **(
            {"secant_reference_k": row["secant_reference_k"]}
            if row.get("secant_reference_k") is not None
            else {}
        ),
        "source_document": row.get("reference"),
        "scale": row.get("scale"),
        "note": row.get("note"),
        **({"caveat": " · ".join(caveats)} if caveats else {}),
    }


def _basic_value(
    field: str, value: Any, unit: Any, sources: Any, *, note: str | None = None
) -> dict[str, Any]:
    """재료 기본 칸(밀도 · 푸아송비) 하나 → **근거가 붙은 값** — 선언 물성(`_declared_value`)과 같은 꼴.

    서버는 칸의 근거를 `column_sources` 에 준다(출처 · 근거 문서 · 받아 온 문헌 등급, VOC 50). 전에는
    그것을 버리고 `declared:material` 만 붙여, 문헌 등급 4(추정)의 밀도가 등급 없이 나갔다(2026-11-15
    전반 점검). 근거가 없으면 「출처 모름」 이다 — 카드는 그 값을 재료 공칭(등급 3)으로 본다.
    """
    row = sources.get(field) if isinstance(sources, dict) else None
    source = str(row.get("source") or "") if isinstance(row, dict) else ""
    out: dict[str, Any] = {"value": value, "unit": unit}
    caveats: list[str] = []
    if isinstance(row, dict) and source:
        tier = row.get("catalog_tier")
        out["origin"] = f"declared:{source}" + (f"+catalog{tier}" if tier is not None else "")
        out["source_document"] = row.get("reference") or None
        if tier is not None:
            out["catalog_tier"] = tier
        # 받아 온 문헌 등급이 있으면 그것이 등급이다(출처보다 먼저 — 백엔드 `tiers.declared_tier`).
        if tier == 4 or (tier is None and source == "estimate"):
            caveats.append("tier 4 — 계산·추정·가정이다. 실측이 아니다")
        if source == "millsheet":
            caveats.append("밀시트 — 그 로트의 값이다")
    else:
        out["origin"] = "declared:material"
        out["source_document"] = None
        caveats.append("출처 모름 — 재료 칸에 적힌 값이고 근거가 남아 있지 않다")
    if note:
        caveats.append(note)
    out["caveat"] = " · ".join(caveats)
    return out


def _source_warnings(card: dict[str, Any]) -> list[str]:
    """카드 근거의 말 전부 — 지을 때 남긴 노트와 **근거 시험의 경고**(처리 경고 · 시편마다 다른
    속도, `source.warnings`). 확정 미리보기가 노트만 실어, 사람은 경고 없는 카드로 보고 확정했다
    (2026-11-15 전반 점검)."""
    source = card.get("source") or {}
    said = [str(one) for one in source.get("notes") or []]
    for one in source.get("warnings") or []:
        if isinstance(one, dict):
            where = one.get("record_name") or one.get("label")
            message = one.get("message") or ""
            said.append(f"{where}: {message}" if where else str(message))
        else:
            said.append(str(one))
    return said


def _card_summary(card: dict[str, Any]) -> dict[str, Any]:
    """카드 한 장 요약 — **초안인지, 지어낸 표가 실렸는지**를 말한다."""
    source = card.get("source") or {}
    caveats: list[str] = []
    if card.get("status") == "draft":
        caveats.append("초안 카드 — 아직 확정되지 않았다")
    if card.get("status") == "deprecated":
        caveats.append("사용 중지된 카드")
    if source.get("declared_only"):
        caveats.append("시험값이 하나도 없다 — 적어 둔 값으로만 만들었다")
    synthetic = source.get("synthetic_plastic")
    if synthetic:
        caveats.append(f"합성 소성 표 — 실측이 아니다({synthetic.get('model')})")
    # **카드에 붙은 코멘트**(2026-09-29) — 근거 시험이 다른 두께의 재료로 옮겨지면 카드는
    # 그대로 두고 코멘트가 붙는다. 확정 카드여도 값이 그 시험을 포함해 계산된 것이다.
    remarks = card.get("remarks") or []
    if any(one.get("kind") == "relocated" for one in remarks):
        caveats.append("근거 시험 일부가 다른 두께의 재료로 옮겨졌다 — 값은 그 시험을 포함해 계산됐다")
    said = [one for one in remarks if one.get("kind") == "comment"]
    if said:
        # **AI 가 남긴 것을 「사람이 남긴」 이라고 적지 않는다**(2026-11-15 전반 점검). 코멘트는
        # 토큰 주인 이름으로 남아서, 다음 AI 가 사람의 검토 의견으로 전했다.
        by_ai = sum(1 for one in said if one.get("via"))
        tail = f"(그중 AI 경유 {by_ai}건 — 사람의 검토 의견이 아닐 수 있다)" if by_ai else ""
        caveats.append(f"코멘트 {len(said)}건{tail} — get_card 의 remarks 를 함께 전하라")
    if card.get("status") == "draft" and any(
        one.get("kind") == "publish_requested" for one in remarks
    ):
        caveats.append("확정 요청이 와 있는 초안")
    return {
        "id": card.get("id"),
        # 사람이 부르는 번호 — 답에서 카드를 가리킬 때는 이것을 쓴다(2026-10-16).
        "code": card.get("code"),
        "label": card.get("label"),
        "status": card.get("status"),
        "test_type": card.get("test_type_key"),
        "orientation": card.get("orientation"),
        "blocks": sorted((card.get("blocks") or {}).keys()),
        "available_formats": card.get("available_formats") or [],
        "sample_count": source.get("sample_count"),
        # **카드를 열어 보지 않고 고르게**(2026-10-16 평가 세트) — 같은 재료에 카드가 셋이면
        # 언제 것인지 · 표가 몇 점인지 보려고 하나씩 열어 호출 상한을 넘었다.
        "point_count": card.get("point_count"),
        "created_at": card.get("created_at"),
        **({"caveat": " · ".join(caveats)} if caveats else {}),
    }


# ── 도구 ──────────────────────────────────────────────────────────────────────


@mcp.tool()
async def get_guide(ctx: Context, topic: str | None = None) -> str:
    """MatNexus 사용 규약 — **먼저 읽어라.**

    단위(전부 SI) · 값의 무게(origin·quality_tier·caveat) · 선언 물성의 층 ·
    전형적인 흐름이 적혀 있다. `topic` 으로 한 절만 받을 수 있다:
    `overview` · `units` · `properties` · `trust` · `layers` · `ontology` ·
    `processing` · `definitions` · `coverage` · `cards` · `statistics` · `viscoelastic` ·
    `workflow` · `exchange` · `absence` · `limits`.
    """
    try:
        text = GUIDE_PATH.read_text(encoding="utf-8")
    except OSError as failed:
        return f"안내 문서를 읽지 못했습니다: {failed}"
    if not topic:
        return text
    # `<!--@ 이름 -->` 마커로 절을 자른다 — 안내가 길어져도 필요한 만큼만 낸다.
    marker = f"<!--@ {topic} -->"
    if marker not in text:
        return f"모르는 주제입니다: {topic}. 인자 없이 부르면 전체가 나옵니다."
    body = text.split(marker, 1)[1]
    return body.split("<!--@", 1)[0].strip()


@mcp.tool()
async def search_materials(
    ctx: Context,
    query: str | None = None,
    family: str | None = None,
    category: str | None = None,
    limit: int = 20,
    mode: str | None = None,
    workspace: str | None = None,
    test_type: str | None = None,
    card: str | None = None,
    thickness_min_mm: float | None = None,
    thickness_max_mm: float | None = None,
    registered_from: str | None = None,
    registered_to: str | None = None,
    sort: str | None = None,
    desc: bool = True,
    offset: int = 0,
) -> dict[str, Any]:
    """사내 재료를 찾는다 — 이름·별칭·분류·**재료 번호**로.

    `query` 는 낱말마다 나눠 AND 로 찾는다(`SECC 1.0` 처럼 순서와 무관). 재료
    번호는 `M-000123` 도 `M-123` 도 닿는다. `mode` 는 `search_all` 과 같다.

    `workspace`(부서 slug) · `test_type`(그 시험이 있는 재료) · `card`(published · any · none) ·
    스펙 두께(mm) · 등록일(YYYY-MM-DD)로 거르고 `sort`(열 이름) · `desc` 로 세운다.
    더 있으면 `next_offset` 을 `offset` 으로.

    돌려주는 것은 목록이라 값은 안 실린다 — 물성은 `get_material(material_id)` 로 본다.
    """
    start = max(0, offset)
    thick = thickness_min_mm is not None or thickness_max_mm is not None
    got = await _get(
        ctx,
        "/materials",
        {
            "q": query,
            "family": family,
            "category": category,
            "limit": max(1, min(limit, MAX_LIMIT)),
            # 아래는 **준 것만** 간다 — 안 주면 전과 같은 요청이다(VOC 42).
            "mode": mode,
            "workspace": workspace,
            "test_type": test_type,
            "card": card,
            "thickness_min": thickness_min_mm,
            "thickness_max": thickness_max_mm,
            # 범위를 줬을 때만 — 서버 기본은 SI(m)다.
            "thickness_unit": "mm" if thick else None,
            "registered_from": registered_from,
            "registered_to": registered_to,
            "sort": sort,
            "desc": None if desc else "false",
            "offset": start or None,
        },
    )
    if "error" in got:
        return got
    out = {
        "total": got.get("total", 0),
        "shown": len(got.get("items", [])),
        "materials": [
            {
                "id": one["id"],
                # **번호를 먼저 낸다.** 이름은 기준정보 개명을 따라 바뀌지만
                # 번호는 안 바뀐다 — 문서에 적을 것은 이쪽이다.
                "code": one.get("code"),
                "name": one.get("record_name"),
                "alias": one.get("alias"),
                "family": one.get("family"),
                "category": one.get("category"),
                "grade": one.get("grade"),
                # **등록한 부서다 — 권한이 아니다.** 전에는 `is_global` 도 실었는데, 받는
                # 쪽이 그것을 「공식 자료인가」 로 읽었고, 전역이 0건이라 「정의가 없다」
                # 고 판단했다(2026-09-24). 공식인지는 카드 확정으로 본다(ADR 0035).
                "workspace": one.get("owner_workspace_name"),
                "sample_count": one.get("sample_count"),
                # `similar` 로 찾았을 때 왜 걸렸나(`search_all` 의 `matched` 와 같다).
                **({"matched": one["matched"]} if one.get("matched") else {}),
            }
            for one in got.get("items", [])
        ],
    }
    return _paged(out, start=start, shown=len(got.get("items", [])), total=got.get("total"))


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value).strip())
    except (ValueError, AttributeError, TypeError):
        return False
    return True


#: 번호 꼴 — 재료 `M` · 시료 `S` · 시편 `P` · 시험 `T` · 카드 `C`. `M-000123` · `M-123` · `m123` 은
#: 같은 번호다(백엔드 `shared/codes.py` 와 같은 꼴).
_CODE_SHAPE = re.compile(r"([MSPTCmsptc])-?(\d{1,6})")

#: 이름 해소가 포함 검색에 **하나만 걸린 것**으로 봤을 때 답의 `matched` 에 다는 말.
_NEAR_NOTE = (
    "이름이 정확히 같지 않다 — 포함 검색에 이것 하나만 걸려 이것으로 봤다. "
    "사람에게 이 대상으로 봤다고 함께 말해라"
)

#: 해소가 검색에서 받아 보는 줄 수 · 후보로 돌려주는 줄 수. 정확히 같은 것이 검색 순서의 앞 다섯
#: 밖에 서면 「여럿」 으로 되물었다 — 받아 보는 것은 넉넉히, 돌려주는 것은 짧게.
_RESOLVE_LIMIT = 20
_RESOLVE_SHOWN = 10


def _code_form(text: str) -> str | None:
    """번호 꼴이면 맞춘 꼴(`M-000123`), 아니면 `None`."""
    shape = _CODE_SHAPE.fullmatch(str(text).strip())
    return f"{shape.group(1).upper()}-{int(shape.group(2)):06d}" if shape else None


def _exact_rows(
    asked: str, rows: list[dict[str, Any]], fields: tuple[str, ...]
) -> list[dict[str, Any]]:
    """이름 · 별칭(`fields`) · 번호가 **정확히 같은** 줄 — 대소문자 · 앞뒤 공백만 무시한다."""
    needle = str(asked).strip().casefold()
    code = _code_form(asked)
    if not needle:
        return []
    return [
        one
        for one in rows
        if (code is not None and str(one.get("code") or "").upper() == code)
        or any(str(one.get(key) or "").strip().casefold() == needle for key in fields)
    ]


def _name_choice(
    asked: str, rows: list[dict[str, Any]], fields: tuple[str, ...], *, write: bool
) -> tuple[str, list[dict[str, Any]]]:
    """포함 검색이 준 줄에서 고른다 → (판정, 줄).

        exact   이름 · 별칭 · 번호가 정확히 같은 것 하나 — 그것으로 본다
        near    정확히 같은 것은 없고 걸린 것이 하나 — **읽기만** 그것으로 보고 메모를 단다
        ask     후보로 되묻는다 — 여럿이거나, **쓰기인데 정확히 같지 않다**
        none    걸린 것이 없다

    전에는 포함 검색에 하나만 걸리면 이름을 안 견주고 그것으로 봤다 — 「SUS304」 에
    `SUS304L 0.5t` 하나만 걸리면 묻지 않고 그 재료에 적었다(2026-11-15 전반 점검).
    """
    exact = _exact_rows(asked, rows, fields)
    if len(exact) == 1:
        return "exact", exact
    if exact:
        return "ask", exact
    if not rows:
        return "none", []
    if len(rows) == 1 and not write:
        return "near", rows
    return "ask", rows


def _note_resolution(asked: str, matched: dict[str, Any]) -> None:
    """이 도구 호출이 정확히 같지 않은 것으로 봤다고 적는다 — `_noting` 이 답에 붙인다."""
    notes = _RESOLVED.get()
    if notes is not None:
        notes.append({"resolved_from": asked, "matched": matched | {"note": _NEAR_NOTE}})


def _material_brief(one: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": one["id"],
        "code": one.get("code"),
        "name": one.get("record_name"),
        **({"alias": one["alias"]} if one.get("alias") else {}),
    }


def _run_brief(one: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": one["id"],
        "code": one.get("code"),
        "name": one.get("record_name"),
        "test_type": one.get("test_type_key"),
    }


async def _resolve_material(
    ctx: Context, material_id: str, *, write: bool = False
) -> str | dict[str, Any]:
    """재료 식별자 — **이름·별칭·번호를 줘도 받아 준다.**

    기준선 3차(2026-09-18)에서 두 번 걸렸다: `deck_readiness("SCATTER_DP600_1.0")` ·
    `get_card("SCATTER_DP600_1.0")`. 사람은 이름으로 말하므로 AI 도 이름을 넣어 보고,
    그때마다 검색 한 번이 더 든다. 정확히 같은 것 하나면 그것으로 보고, 여럿이면 **고르라고
    후보를 준다** — 조용히 첫 번째를 집으면 엉뚱한 재료의 덱이 나간다.

    **정확히 같지 않은 것 하나**는 읽기면 그것으로 보고 답에 `resolved_from` · `matched` 를 단다.
    **쓰기(`write`, dry_run 을 받는 도구)면 후보로 되묻는다** — 짐작한 재료에 적으면 되돌릴 사람이
    그 사실을 모른다(`_name_choice`).
    """
    if _looks_like_uuid(material_id):
        return material_id
    found = await _get(ctx, "/materials", {"q": material_id, "limit": _RESOLVE_LIMIT})
    if isinstance(found, dict) and "error" in found:
        return found
    items = found.get("items", []) if isinstance(found, dict) else []
    verdict, rows = _name_choice(material_id, items, ("record_name", "alias"), write=write)
    if verdict == "exact":
        return str(rows[0]["id"])
    if verdict == "near":
        _note_resolution(material_id, _material_brief(rows[0]))
        return str(rows[0]["id"])
    if verdict == "none":
        return {
            "error": f"그런 재료가 없습니다: {material_id}",
            "hint": "`search_materials(query=...)` 로 먼저 찾으세요 — 이름이 조금 달라도 걸립니다.",
        }
    candidates = [_material_brief(one) for one in rows[:_RESOLVE_SHOWN]]
    if len(rows) == 1:
        return {
            "error": f"'{material_id}' 와 이름 · 별칭 · 번호가 정확히 같은 재료가 없습니다 — 걸린 것은 "
            "아래 하나입니다. 쓰기는 짐작한 대상에 하지 않으니, 이 재료가 맞는지 사람에게 확인하고 "
            "id 로 다시 부르세요.",
            "candidates": candidates,
        }
    return {
        "error": f"'{material_id}' 로 재료가 여럿입니다 — 하나를 골라 id 로 다시 부르세요.",
        "candidates": candidates,
    }


async def _resolve_run(
    ctx: Context, test_run_id: str, *, write: bool = False
) -> str | dict[str, Any]:
    """시험 식별자 — **이름 · 번호를 줘도 받아 준다.** 여럿이면 후보를 준다.

    기준선(visco-01, 2026-09-19)에서 AI 가 시험 **이름**을 넣고 거절당해 목록으로 한 번
    더 돌았다 — 재료·카드에서 이미 고친 자리와 같은 구멍이다. 정확히 같지 않은 것 하나는
    재료와 같다 — 읽기는 메모를 달고, 쓰기는 되묻는다(`_resolve_material`).
    """
    if _looks_like_uuid(test_run_id):
        return test_run_id
    found = await _get(ctx, "/test-runs", {"q": test_run_id, "limit": _RESOLVE_LIMIT})
    if isinstance(found, dict) and "error" in found:
        return found
    items = found.get("items", []) if isinstance(found, dict) else []
    verdict, rows = _name_choice(test_run_id, items, ("record_name",), write=write)
    if verdict == "exact":
        return str(rows[0]["id"])
    if verdict == "near":
        _note_resolution(test_run_id, _run_brief(rows[0]))
        return str(rows[0]["id"])
    if verdict == "none":
        return {
            "error": f"그런 시험이 없습니다: {test_run_id}",
            "hint": "`list_test_runs(query=...)` 로 먼저 찾으세요.",
        }
    candidates = [_run_brief(one) for one in rows[:_RESOLVE_SHOWN]]
    if len(rows) == 1:
        return {
            "error": f"'{test_run_id}' 와 이름 · 번호가 정확히 같은 시험이 없습니다 — 걸린 것은 아래 "
            "하나입니다. 쓰기는 짐작한 대상에 하지 않으니, 이 시험이 맞는지 사람에게 확인하고 id 로 "
            "다시 부르세요.",
            "candidates": candidates,
        }
    return {
        "error": f"'{test_run_id}' 로 시험이 여럿입니다 — 하나를 골라 id 로 다시 부르세요.",
        "candidates": candidates,
    }


#: 카드 번호 꼴(2026-10-16) — `C-000038` · `C-38` · `c38` 은 같은 번호다(백엔드 `codes`).
_CARD_CODE = re.compile(r"[Cc]-?(\d{1,6})")


def _temperature_field(value: float | str | None) -> dict[str, Any]:
    """묶음의 시험 온도를 요청 칸으로 — **안 주면 칸을 뺀다**(2026-11-15). 서버는 「안 보냄」 과
    `null`(미기재 묶음)을 가른다: 안 보내면 그 방향의 묶음이 하나일 때만 받고, 둘 이상이면
    있는 온도를 대며 거절한다. 「none」 은 미기재 묶음, 숫자는 K."""
    if value is None:
        return {}
    if isinstance(value, str) and value.strip().lower() in ("none", "null", "미기재"):
        return {"temperature_k": None}
    return {"temperature_k": float(value)}


async def _resolve_card(
    ctx: Context, card_id: str, *, write: bool = False
) -> str | dict[str, Any]:
    """카드 식별자 — 번호(`C-000038`) · 이름(라벨) · 재료 이름을 줘도 받아 준다. 여럿이면
    후보를 준다. **정확히 같지 않은 것 하나**는 읽기면 그것으로 보고 메모를 달고, 쓰기면
    되묻는다(`_resolve_material` 과 같은 규칙 — 전에는 라벨에 포함만 돼도 묻지 않고 그 카드에
    코멘트 · 확정 요청을 했다, 2026-11-15)."""
    if _looks_like_uuid(card_id):
        return card_id
    shape = _CARD_CODE.fullmatch(str(card_id).strip())
    if shape:
        wanted = f"C-{int(shape.group(1)):06d}"
        got = await _get(ctx, "/fitting/cards", {"q": wanted, "limit": 5})
        if isinstance(got, dict) and "error" in got:
            return got
        for one in got.get("items", []) if isinstance(got, dict) else []:
            if one.get("code") == wanted:
                return str(one["id"])
        # **「빈 번호」 로 단정하지 않게**(2026-10-16 AI 평가) — 재료가 휴지통에 든 카드 · 볼 수
        # 없는 부서의 카드도 목록에 안 뜬다. 번호는 지워도 재사용하지 않는다.
        return {
            "error": f"{wanted} 카드가 보이지 않습니다 — 없는 번호이거나, 재료가 휴지통에 있거나, "
            "이 토큰으로 볼 수 없는 카드입니다. 번호는 재사용하지 않으니 사람에게 어디서 본 "
            "번호인지 물어라."
        }
    # **서버에 건다**(2026-11-15 전반 점검) — 전에는 최근 200장만 받아 손으로 걸러, 카드가
    # 200장을 넘으면 옛 카드가 「없다」 가 되고 같은 이름이 안팎에 하나씩이면 묻지 않고 안쪽
    # 것을 골랐다(쓰기 도구의 대상이 조용히 바뀐다).
    found = await _get(ctx, "/fitting/cards", {"q": str(card_id).strip(), "limit": 200})
    if isinstance(found, dict) and "error" in found:
        return found
    needle = str(card_id).strip().lower()
    items = [
        one
        for one in (found.get("items", []) if isinstance(found, dict) else [])
        if needle in str(one.get("label", "")).lower()
        or needle in str(one.get("material_name", "")).lower()
    ]
    verdict, rows = _name_choice(card_id, items, ("label",), write=write)
    if verdict == "exact":
        return str(rows[0]["id"])
    if verdict == "near":
        _note_resolution(card_id, _card_summary(rows[0]) | {"material": rows[0].get("material_name")})
        return str(rows[0]["id"])
    if verdict == "ask" and len(items) == 1:
        return {
            "error": f"'{card_id}' 와 라벨이 정확히 같은 카드가 없습니다 — 걸린 것은 아래 하나입니다. "
            "쓰기는 짐작한 대상에 하지 않으니, 이 카드가 맞는지 사람에게 확인하고 id 로 다시 부르세요.",
            "candidates": [_card_summary(one) | {"material": one.get("material_name")} for one in items],
        }
    if not items:
        return {
            "error": f"그런 카드가 없습니다: {card_id}",
            "hint": "`deck_readiness(material_id)` 가 ready 면 `formats[].card_id` 가 그 카드다."
            " 없으면 `list_cards(material_id=...)`.",
        }
    return {
        "error": f"'{card_id}' 로 카드가 여럿입니다 — 하나를 골라 id 로 다시 부르세요.",
        # 고를 근거를 함께 준다 — 없으면 하나씩 열어 본다(2026-10-16 평가 세트).
        "candidates": [_card_summary(one) | {"material": one.get("material_name")} for one in items[:10]],
    }


@mcp.tool()
async def get_material(ctx: Context, material_id: str) -> dict[str, Any]:
    """재료 하나 — 기본 칸·선언 물성·물성 카드·문헌 연결.

    **「이 재료에 뭐가 있나 · 잰 값과 문헌값이 각각 뭐냐」 는 여기가 아니라
    `property_coverage(material_id)` 다** — 여기엔 시험으로 잰 값과 등급이 없다.

    **모든 값에 `origin` 이 붙는다**(measured · declared:… · synthetic · catalog) — 기본 칸도
    근거 문서(`source_document`)와. `caveat`(출처 모름 · 추정 · 초안)는 그대로 사람에게 전한다.

    **값은 전부 정본 SI 다** — 선언 물성(응력 Pa · 온도 K)도 기본 칸(`basics`, 밀도 kg/m3)도.
    **단위가 함께** 오니 그 단위로 읽어라. 화면은 밀도를 tonne/mm3 로 보인다(7.85e-9 도 같은 값).

    **이름 · 재료 번호를 줘도 된다** — 정확히 같지 않은 하나로 봤으면 `resolved_from` · `matched`
    가 붙는다. 여럿이면 후보를 준다.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    material_id = resolved
    material = await _get(ctx, f"/materials/{material_id}")
    if "error" in material:
        return material

    cards = await _get(ctx, "/fitting/cards", {"material_id": material_id, "limit": 20})
    link = await _get(ctx, f"/catalog/links/{material_id}")

    basics: dict[str, Any] = {}
    sources = material.get("column_sources")
    density, density_unit = _density_si(material)
    if density is not None:
        # **단위를 이름에 박지 않는다** — 실측(2026-09-06)에서 2680 kg/m3 인 알루미늄이
        # `density_kg_m3: 2.68e-09` 로 나갔다. 값과 단위를 함께 싣고, 값은 SI 다
        # (`_density_si`) — 선언 물성과 한 응답에서 계가 갈리지 않게(2026-09-24).
        basics["density"] = _basic_value(
            "density",
            density,
            density_unit,
            sources,
            note="재료의 공칭값 — 시료 실측이 있으면 카드는 그쪽을 먼저 쓴다",
        )
    if material.get("poisson_ratio") is not None:
        basics["poisson_ratio"] = _basic_value(
            "poisson_ratio", material["poisson_ratio"], "1", sources
        )

    out: dict[str, Any] = {
        "id": material["id"],
        "code": material.get("code"),
        "name": material.get("record_name"),
        "alias": material.get("alias"),
        "classification": {
            "family": material.get("family"),
            "category": material.get("category"),
            "grade": material.get("grade"),
            "details": material.get("details"),
        },
        # 등록한 부서 — 권한도 공식 여부도 아니다(위 `search_materials` 참조).
        "workspace": material.get("owner_workspace_name"),
        "basics": basics,
        "declared_properties": [
            _declared_value(row) for row in material.get("declared_properties") or []
        ],
        "sample_count": material.get("sample_count"),
        "note": material.get("note"),
    }
    if isinstance(cards, dict) and "error" not in cards:
        out["cards"] = [_card_summary(one) for one in cards.get("items", [])]
        # 20장에서 자른다 — 더 있으면 말한다(전에는 「카드는 이것뿐」 으로 읽혔다).
        total = cards.get("total")
        if isinstance(total, int) and total > len(out["cards"]):
            out["cards_total"] = total
            out["cards_note"] = (
                f"최근 {len(out['cards'])}장만 실었다 — 전부는 list_cards(material_id=…)"
            )
    elif isinstance(cards, dict):
        out["cards_error"] = cards["error"]  # 못 읽었다 — 「카드 없음」 이 아니다
    if isinstance(link, dict) and "error" not in link and link.get("catalog_material_id"):
        out["catalog_link"] = {
            "catalog_material_id": link["catalog_material_id"],
            "name": link.get("name"),
            "value_count": link.get("value_count"),
            "hint": "문헌 값은 catalog 도구로 본다 — quality_tier 를 함께 읽어라",
        }
    elif isinstance(link, dict) and "error" in link:
        # 못 읽었다 — 「연결 없음」 이 아니다(2026-11-28 전반 점검: 조용히 빼서 연결이 없는 줄 알았다).
        # 연결이 없으면 백엔드는 빈 연결로 답한다(404 가 아니다).
        out["catalog_link_error"] = link["error"]
    return out


@mcp.tool()
async def list_material_parts(
    ctx: Context,
    material_id: str,
    q: str | None = None,
    product: str | None = None,
    division: str | None = None,
    limit: int = 30,
    offset: int = 0,
) -> dict[str, Any]:
    """사내 재료가 **쓰인 부품** — 파트명 · 부품코드 · 제품 · 사업부(BOM 에서 들인 것 · 적은 것).

    「이 재료가 어느 제품에 쓰이나」 는 `products`(제품마다 부품 수, 거르기 전 전체)로 답한다.
    `q` 는 파트명 · 부품코드 · 제품 · 비고의 글자. 반대로 부품표로 재료를 찾는 것은 `match_bom`.
    더 있으면 `next_offset` 을 `offset` 으로.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    start = max(0, offset)
    got = await _get(
        ctx,
        f"/materials/{resolved}/parts",
        {
            "q": q,
            "product": product,
            "division": division,
            "limit": max(1, min(limit, MAX_LIMIT)),
            "offset": start or None,
        },
    )
    if "error" in got:
        return got
    items = got.get("items") or []
    total = int(got.get("total") or 0)
    out = {
        "material_id": resolved,
        "total": total,
        "products": [
            {"product": one.get("value"), "parts": one.get("count")}
            for one in got.get("products") or []
        ][:20],
        "divisions": [
            {"division": one.get("value"), "parts": one.get("count")}
            for one in got.get("divisions") or []
        ][:20],
        "parts": [
            {
                "part": one.get("part"),
                "part_code": one.get("part_code"),
                "product": one.get("product"),
                "division": one.get("division"),
                "source": one.get("source"),
                **({"source_ref": one["source_ref"]} if one.get("source_ref") else {}),
            }
            for one in items
        ],
    }
    return _paged(out, start=start, shown=len(items), total=total)


@mcp.tool()
async def convert_unit(
    ctx: Context,
    from_unit: str,
    value: float | None = None,
    to_unit: str | None = None,
    values: list[float] | None = None,
) -> dict[str, Any]:
    """단위 환산 — **네가 곱하지 말고 서버에 시켜라**(2026-09-19).

    안내가 「환산하지 마라」 고 말해 왔는데 시킬 손잡이가 없었다. 손잡이가 없으면 말은
    지켜지지 않는다 — tonne/mm³ 를 kg/m³ 로 옮기며 10¹² 을 세는 것은 사람도 자주
    틀리고, 틀린 숫자는 그럴듯하게 남는다.

        value       숫자 하나 — 같은 단위의 숫자가 여럿이면 `values` 로 한 번에
        from_unit   받은 표기 그대로 — `W/(m*K)`·`kgf/mm2`·`°C`·`tonne/mm3` 다 된다
        to_unit     비우면 그 차원의 **저장 단위(SI)** 로

    돌려주는 `from_unit`·`to_unit` 은 정본 표기다 — 사람에게 옮길 때 그것을 적어라.
    차원이 다르면 거절한다(「항복강도를 °C 로」). 모르는 단위는 **왜** 모르는지가
    실려 온다: 「표에 없다」 와 「대소문자로 뜻이 갈린다(`MPa.s`)」 는 다음 할 일이
    다르다 — 뒤엣것은 사람에게 어느 쪽인지 물어라.

    **덱의 단위계는 이 도구로 맞추지 않는다.** 덱은 `render_card_deck(units=...)` 가
    통째로 바꾼다 — 값 하나씩 옮기면 한 줄을 빠뜨린다.
    """
    if values:
        # **한 번에 여럿**(2026-10-16 평가) — 분포 하나를 MPa 로 옮기며 숫자마다 불러 호출이 네 번
        # 늘었다. 서버는 한 값씩 받으니 여기서 돈다 — 대화의 호출은 한 번이다.
        done: list[Any] = []
        last: dict[str, Any] = {}
        for one in values:
            got = await _get(
                ctx,
                "/units/convert",
                {"value": one, "from": from_unit, **({"to": to_unit} if to_unit else {})},
            )
            if isinstance(got, dict) and "error" in got:
                return got
            last = got if isinstance(got, dict) else {}
            done.append(last.get("result"))
        # 받은 값과 바꾼 값을 같은 차례로 — 한 값씩의 `value` · `result` · `si_value` 는 뺀다.
        keep = {k: v for k, v in last.items() if k not in ("value", "result", "si_value")}
        return {**keep, "values": list(values), "results": done}
    if value is None:
        return {"error": "value 나 values 중 하나를 주세요."}
    params: dict[str, Any] = {"value": value, "from": from_unit}
    if to_unit:
        params["to"] = to_unit
    return await _get(ctx, "/units/convert", params)


@mcp.tool()
async def list_condition_fields(ctx: Context, test_type: str) -> dict[str, Any]:
    """이 시험 종류의 **조건 칸** — 의뢰·시험 조건을 적기 **전에** 본다(2026-09-19).

    `create_commission` 의 `items[].conditions` 와 시험 등록의 조건은 **이 키로만**
    받는다. 키를 지어 적으면 서버가 거절하거나, 더 나쁘게는 조건 검색에 안 걸린다
    (`canonical_key` 가 없는 칸은 「80 °C 값」 을 찾을 때 빠진다).

        fields[]    key · label · si_unit · dimension · choices · is_required ·
                    canonical_key(표준 조건 키 — 비면 조건 검색에 안 걸린다)
        standard[]  표준 조건 어휘 — key · label · si_unit · aliases · help

    값은 **입력 단위 그대로** 적고 단위는 `condition_units` 에 따로 준다(`{"temperature":
    "degC"}`). SI 로 손수 바꾸지 마라 — 서버가 한다.
    """
    types = await _get(ctx, "/test-types")
    if isinstance(types, dict) and "error" in types:
        return types
    needle = str(test_type).strip().lower()
    found = next(
        (
            one
            for one in (types if isinstance(types, list) else [])
            if str(one.get("key", "")).lower() == needle
            or str(one.get("label", "")).lower() == needle
        ),
        None,
    )
    if found is None:
        return {
            "error": f"그런 시험 종류가 없습니다: {test_type}",
            "known": [
                {"key": one.get("key"), "label": one.get("label")}
                for one in (types if isinstance(types, list) else [])
            ],
        }
    standard = await _get(ctx, "/test-types/standard-conditions")
    return {
        "test_type": {"key": found.get("key"), "label": found.get("label")},
        "fields": [
            {
                "key": one.get("key"),
                "label": one.get("label"),
                "value_type": one.get("value_type"),
                "si_unit": one.get("si_unit"),
                "dimension": one.get("dimension"),
                "choices": one.get("choices"),
                "is_required": one.get("is_required"),
                "canonical_key": one.get("canonical_key"),
            }
            for one in found.get("conditions") or []
        ],
        "standard": standard if isinstance(standard, list) else [],
        "note": "conditions 는 위 fields[].key 로만 적는다. 값은 입력 단위 그대로, "
        "단위는 condition_units 에 따로.",
    }


@mcp.tool()
async def list_unit_systems(ctx: Context) -> dict[str, Any]:
    """덱을 낼 수 있는 **단위계 목록** — 덱을 뽑기 전에 먼저 고른다.

    솔버 덱은 단위를 선언하지 않는다(LS-DYNA 가 그렇다). 그래서 **한 덱 안의
    모든 재료가 같은 계여야 하고**, 계가 섞이면 조용히 1000배 틀린 답이 나온다 —
    이 목록의 `key` 를 덱 도구에 그대로 넘긴다.

    `declaration` 은 덱 머리에 적히는 줄이다(`tonne, mm, s, MPa`). 사용자가 만든
    계도 함께 나온다(`builtin=false`).
    """
    got = await _get(ctx, "/fitting/unit-systems")
    if isinstance(got, dict) and "error" in got:
        return got
    return {
        "systems": [
            {
                "key": one.get("key"),
                "label": one.get("label"),
                "declaration": one.get("declaration"),
                "is_default": one.get("is_default"),
                "builtin": one.get("builtin"),
            }
            for one in got
        ],
        "hint": (
            "덱 도구의 units 인자에 key 를 넘긴다. 기본은 mm_n_tonne(판재 CAE 관행)이고"
            " SI 가 아니다 — 받는 쪽 해석 모델의 계를 사용자에게 확인하고 넘겨라."
        ),
    }


# ── 문헌 카탈로그 (2단계) ─────────────────────────────────────────────────────


def _warned(got: dict[str, Any]) -> dict[str, Any]:
    """서버의 조건 칸 경고(ADR 0071) — 있을 때만 싣는다. 막지 않지만 사람에게 옮긴다."""
    warnings = [one.get("message") for one in got.get("warnings") or []]
    return {"warnings": warnings} if warnings else {}


def _catalog_value(row: dict[str, Any]) -> dict[str, Any]:
    """문헌 값 하나 → **등급과 출처가 붙은 값.**

    tier 4 는 계산·추정·가정이다 — 이 표지가 빠지면 AI 가 그 숫자를 실측처럼
    옮긴다. 대표가 아닌 값도 숨기지 않는다(왜 밀렸는지 함께 낸다).
    """
    tier = row.get("quality_tier")
    source = row.get("source") or {}
    caveats: list[str] = []
    if tier == 4:
        caveats.append("tier 4 — 계산·추정·가정이다. 실측이 아니다")
    if (row.get("conditions") or {}).get("assumption") is True:
        caveats.append("가정값으로 표시돼 있다")
    if not row.get("representative"):
        caveats.append(f"대표값이 아니다(밀린 자리: {row.get('separated_by')})")
    bound = row.get("bound")
    if bound:
        # 하한 · 상한 줄이 대표로 서는 물성이 있다(범위 가운데 값이 없을 때) — 대표값처럼 옮기면
        # 범위의 끝이 그 물성의 값이 된다(2026-11-17).
        caveats.append(f"문헌 범위의 {'하한' if bound == 'lower' else '상한'}값이다 — 가운데 값이 아니다")
    return {
        # 넣은 것을 확인하고 지울 대상을 찾으려면 id 가 있어야 한다(ADR 0068).
        "id": row.get("id"),
        **({"series_id": row["series_id"]} if row.get("series_id") else {}),
        "property": row.get("property_name"),
        "property_key": row.get("property_key"),
        "domain": row.get("domain"),
        "value": (
            row.get("value_num") if row.get("value_num") is not None else row.get("value_text")
        ),
        "unit": row.get("unit"),
        "uncertainty": row.get("uncertainty"),
        # 관리 표지(고친 내력 · 판정 메모)는 뺀다 — 화면도 대표값도 안 쓴다(`catalog_rows`).
        "conditions": catalog_rows.semantic_conditions(row.get("conditions")),
        "method": row.get("method"),
        "quality_tier": tier,
        # `local` 은 MatNexus 에서 직접 넣은 값 — 이관해 온 값과 같이 서되 구별된다.
        "origin": row.get("origin") or "catalog",
        **({"created_by": row["created_by"]} if row.get("created_by") else {}),
        "source": (
            {
                "title": source.get("title"),
                "year": source.get("year"),
                "doi": source.get("doi"),
                "kind": source.get("kind"),
                "detail": row.get("source_detail"),
            }
            if source
            else None
        ),
        "representative": row.get("representative"),
        **({"bound": bound} if bound else {}),
        **({"caveat": " · ".join(caveats)} if caveats else {}),
    }


@mcp.tool()
async def search_catalog(
    ctx: Context,
    query: str,
    category: str | None = None,
    limit: int = 10,
    subsystem: str | None = None,
    manufacturer: str | None = None,
    domain: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """**문헌 물성 카탈로그**에서 재료를 찾는다(42,209건 · 출처와 등급이 붙어 있다).

    사내 재료(`search_materials`)와 **다른 세계**다 — 여기는 실물 없이 문헌·
    데이터시트에서 채굴한 값이고, 사내 재료와는 연결·채택으로 만난다.

    값은 안 실린다(재료마다 수십 건이다) — `get_catalog_material(catalog_material_id)` 로 본다.
    `domain` 은 그 분야의 값이 있는 재료만. 더 있으면 `next_offset` 을 `offset` 으로.
    """
    start = max(0, offset)
    got = await _get(
        ctx,
        "/catalog/materials",
        {
            "q": query,
            "category": category,
            "limit": max(1, min(limit, MAX_LIMIT)),
            # **준 것만** 간다 — 안 주면 전과 같은 요청이다(VOC 42).
            "subsystem": subsystem,
            "manufacturer": manufacturer,
            "domain": domain,
            "offset": start or None,
        },
    )
    if "error" in got:
        return got
    out = {
        "total": got.get("total", 0),
        "materials": [
            {
                "id": one["id"],
                "name": one.get("name"),
                "category": one.get("category"),
                "subsystem": one.get("subsystem"),
                "manufacturer": one.get("manufacturer"),
                "grade": one.get("grade"),
                "value_count": one.get("value_count"),
            }
            for one in got.get("items", [])
        ],
        "hint": "값이 많은 재료가 먼저 온다 — 쓸 것이 많다는 뜻이다.",
    }
    return _paged(out, start=start, shown=len(got.get("items", [])), total=got.get("total"))


@mcp.tool()
async def get_catalog_material(
    ctx: Context,
    catalog_material_id: str,
    domain: str | None = None,
    property_keys: list[str] | None = None,
    limit: int = 60,
) -> dict[str, Any]:
    """문헌 재료 하나의 **물성** — 값·조건·등급·출처.

    같은 물성에 값이 여럿이면 **대표값이 먼저** 오고 밀린 후보도 이유와 함께
    온다(`representative`·`separated_by`).

    ## 좁혀서 물어라 — 안 그러면 답이 안 읽힌다

    값이 786개인 재료가 있다(솔더 합금: Anand 상수만 224개). 전부 받으면 응답이
    수 MB 가 되고, 그러면 **당신의 문맥이 그것으로 다 찬다** — 실측(2026-09-10):
    AI 가 이 응답을 다 못 읽어서 제 대화 기록을 뒤져 물성 키를 찾아냈다.

        domain          `mechanical`·`thermal`·`physical`·`electrical`·`optical`
        property_keys   아는 키만 콕 집는다 (`resolve_property` 로 푼 것)
        limit           기본 60. 잘리면 `omitted` 로 몇 개가 남았는지 말해 준다

    **파라미터 벌(Anand·Prony 같은 것)은 여기서 찾지 마라** — 그 항은 `property_keys` 로 콕 집을
    때만 온다(`parameter_terms_omitted`). `get_catalog_parameter_sets` 가 벌로 묶어 준다.

    **곡선 · 산점의 점은 `values` 에 없다**(대표 점만) — `get_catalog_series(series_id)`.

    **tier 4 는 추정·가정이다.** `caveat` 가 붙은 값을 실측처럼 옮기지 않는다.
    """
    got = await _get(ctx, f"/catalog/materials/{catalog_material_id}")
    if "error" in got:
        return got
    wanted = {one.lower() for one in property_keys or []}
    rows = [
        row
        for row in got.get("values", [])
        if (not domain or row.get("domain") == domain)
        and (not wanted or str(row.get("property_key", "")).lower() in wanted)
    ]
    # **계수 묶음의 항은 키를 콕 집었을 때만** — 안 그러면 Anand 9항 · Prony 항이 60칸을 먼저 채운다.
    terms = 0 if wanted else sum(1 for row in rows if row.get("formula_term"))
    if terms:
        rows = [row for row in rows if not row.get("formula_term")]
    total = len(rows)
    # **대표값을 먼저 남긴다.** 잘라야 한다면 밀린 후보부터 버리는 것이 맞다 —
    # 받아 갈 수 있는 값은 대표값이다.
    rows.sort(key=lambda one: (not one.get("representative"), one.get("quality_tier") or 9))
    cut = max(1, limit)
    values = [_catalog_value(row) for row in rows[:cut]]
    tiers: dict[str, int] = {}
    for one in values:
        key = f"tier{one['quality_tier']}"
        tiers[key] = tiers.get(key, 0) + 1
    # 벌이 555개인 재료가 있다(2026-10-24) — 좁혔으면 그 물성의 벌만, 그래도 앞의 것만.
    series = [
        one
        for one in got.get("series") or []
        if (not domain or any(c.get("domain") == domain for c in one.get("columns") or []))
        and (
            not wanted
            or any(str(c.get("property_key", "")).lower() in wanted for c in one.get("columns") or [])
        )
    ]
    return {
        "id": got["id"],
        "name": got.get("name"),
        "category": got.get("category"),
        "subsystem": got.get("subsystem"),
        "manufacturer": got.get("manufacturer"),
        "material_class": got.get("material_class"),
        "grade": got.get("grade"),
        "description": got.get("description"),
        "total_values": total,
        "shown_values": len(values),
        "omitted": max(0, total - len(values)),
        # 이 재료의 값은 **이것이 전부**인가 — `omitted` 가 0 이면 그렇다.
        "complete": total <= len(values),
        **({"parameter_terms_omitted": terms} if terms else {}),
        "tier_counts": tiers,
        "values": values,
        "series_total": len(series),
        "series": [
            {
                "id": one.get("id"),
                "kind": one.get("kind"),
                "label": one.get("label"),
                "x_key": one.get("x_key"),
                "columns": [column.get("property_key") for column in one.get("columns") or []],
                "point_count": one.get("point_count"),
                "source": (one.get("source") or {}).get("title"),
                "batch_key": one.get("batch_key"),
            }
            for one in series[:SERIES_SHOWN]
        ],
        **(
            {
                "hint": (
                    f"{total - len(values)}개를 안 보였습니다. `domain` 이나 "
                    "`property_keys` 로 좁히세요 — 파라미터 벌은 "
                    "`get_catalog_parameter_sets` 가 묶어 줍니다."
                )
            }
            if total > len(values)
            else {}
        ),
        **(
            {
                "series_hint": (
                    f"벌 {len(series) - SERIES_SHOWN}개를 안 보였습니다 — `property_keys` 로 "
                    "좁히세요."
                )
            }
            if len(series) > SERIES_SHOWN
            else {}
        ),
    }


#: `get_catalog_material` 이 싣는 벌 머리 수.
SERIES_SHOWN = 30

#: `get_catalog_series` 가 싣는 점 수.
POINTS_SHOWN = 200


@mcp.tool()
async def get_catalog_series(ctx: Context, series_id: str) -> dict[str, Any]:
    """문헌 곡선 · 산점 한 벌의 점(`get_catalog_material` 의 `series[].id`).

    출처 · 등급 · 조건은 벌에 하나, 점에는 x · 값 · 줄 조건(런아웃)만. 값은 `columns[].unit`,
    x 는 `x_unit`. 200점까지.
    """
    got = await _get(ctx, f"/catalog/series/{series_id}/points")
    if "error" in got:
        return got
    head = got.get("series") or {}
    points = got.get("points") or []
    return {
        "id": head.get("id"),
        "kind": head.get("kind"),
        "label": head.get("label"),
        "x_key": head.get("x_key"),
        "x_unit": head.get("x_unit"),
        "columns": [
            {
                "property_key": one.get("property_key"),
                "unit": one.get("unit"),
                "count": one.get("count"),
                "low": one.get("low"),
                "high": one.get("high"),
            }
            for one in head.get("columns") or []
        ],
        "conditions": head.get("conditions"),
        "method": head.get("method"),
        "quality_tier": head.get("quality_tier"),
        "source": head.get("source"),
        "source_detail": head.get("source_detail"),
        "batch_key": head.get("batch_key"),
        "point_count": len(points),
        "points": [
            {
                "x": one.get("x"),
                "property_key": one.get("property_key"),
                "value": one.get("value"),
                **({"term": one["term"]} if one.get("term") else {}),
                **({"row": one["row_conditions"]} if one.get("row_conditions") else {}),
            }
            for one in points[:POINTS_SHOWN]
        ],
        "omitted": max(0, len(points) - POINTS_SHOWN),
    }


@mcp.tool()
async def preview_synthetic_curve(ctx: Context, catalog_material_id: str) -> dict[str, Any]:
    """문헌 재료의 **합성 소성 곡선** — 덱의 「곡선 합성」 이 스칼라(E · 항복 · 인장 · 연신율)로
    지을 것과 같은 계산. **실측이 아니다** — 답할 때 그렇게 말한다. 못 지으면 `why`.
    곡선은 `[변형률, 응력 Pa]` 20점으로 솎는다(덱에는 `table_points` 점이 실린다).
    `notes` 가 「덱은 이 합성 곡선 대신 문헌 실측 곡선 …」 이라고 하면 **덱은 이 곡선이 아니라
    문헌의 잰 곡선을 쓴다** — 그 사실을 먼저 전한다.
    """
    got = await _get(ctx, f"/catalog/materials/{catalog_material_id}/synthetic-curve")
    if "error" in got:
        return got
    if not got.get("ok"):
        return {"ok": False, "why": got.get("why")}
    pairs = list(zip(got.get("strain") or [], got.get("stress") or [], strict=False))
    return {
        "ok": True,
        "model": got.get("model"),
        "note": got.get("note"),
        "inconsistent": got.get("inconsistent"),
        "youngs_modulus_pa": got.get("youngs_modulus"),
        "inputs": got.get("inputs") or [],
        "table_points": got.get("table_points"),
        "curve": [[strain, stress] for strain, stress in _thin(pairs, 20)],
        "notes": got.get("notes") or [],
        "caveat": "합성 곡선 — 실측이 아니다",
    }


# ── 측정법 (2단계) ────────────────────────────────────────────────────────────


@mcp.tool()
async def how_to_measure(ctx: Context, property_key: str) -> dict[str, Any]:
    """**이 물성은 무엇으로 어떻게 재는가** — 기법·시험 규격·장비.

    `property_key` 는 카탈로그 물성 키다(`mechanical.youngs_modulus` 처럼 —
    `get_catalog_material` 응답의 `property_key` 를 그대로 넘긴다).

    **우리 장비는 `owned` 가 TestScope 에 물은 답이다**(보유 장비 · 교정의 정본).
    `state` 가 unlinked · off · error 면 「모름」 — 「없다」 는 none 일 때만 말한다.
    """
    got = await _get(ctx, f"/metrology/by-property/{property_key}")
    if "error" in got:
        # **도메인을 안 붙이면 못 찾는다.** `yield_strength` 가 아니라
        # `mechanical.yield_strength` 다 — 다음 수를 알려 주지 않으면 AI 는
        # 「그 물성은 못 잽니다」 로 결론지어 사람에게 옮긴다(실측 2026-09-10).
        if "." not in property_key:
            got = dict(got)
            got["hint"] = (
                f"'{property_key}' 에 도메인이 안 붙었습니다. `resolve_property"
                f"(\"{property_key}\")` 로 온전한 키를 먼저 푸세요 —"
                " `mechanical.yield_strength` 같은 모양이어야 합니다."
            )
        return got
    techniques = []
    for group in got.get("techniques", []):
        rows = []
        for one in group.get("capabilities", []):
            instrument = one.get("instrument") or {}
            rows.append(
                {
                    "instrument": f"{instrument.get('vendor')} {instrument.get('model')}",
                    "standard": one.get("standard"),
                    "range": [
                        one.get("range_min"),
                        one.get("range_max"),
                        one.get("range_unit"),
                    ],
                    "specimen_temperature_k": [
                        one.get("temperature_min_k"),
                        one.get("temperature_max_k"),
                    ],
                    "resolution": one.get("resolution"),
                    "accuracy": one.get("accuracy"),
                    **(
                        {"caveat": "물성-장비 매핑 확신도가 낮다 — 확인이 필요하다"}
                        if one.get("mapping_confidence") not in (None, "high")
                        else {}
                    ),
                }
            )
        techniques.append(
            {"technique": group.get("technique") or "기법 미정", "instruments": rows}
        )
    # 우리 장비는 TestScope 에 묻는다(ADR 0069) — 원본(MaterialTwin)의 `owned` 는 전부 거짓이었다.
    mine = await _get(ctx, f"/metrology/by-property/{property_key}/owned")
    if "error" in mine:
        mine = {"state": "error", "message": str(mine["error"])}
    return {
        "property": got.get("name"),
        "property_key": got.get("property_key"),
        "si_unit": got.get("si_unit"),
        "test_standard": got.get("test_standard"),
        "techniques": techniques,
        "owned": {
            key: mine.get(key)
            for key in ("state", "message", "test_items", "suggested", "equipment_total", "link")
        }
        | {
            "equipment": [
                {
                    key: one.get(key)
                    for key in (
                        "name",
                        "asset_no",
                        "status",
                        "workspace",
                        "location",
                        "contact",
                        "calibration_due_on",
                        "link",
                    )
                }
                for one in (mine.get("equipment") or [])[:10]
            ]
        },
    }


# ── 시험과 카드 (2단계) ───────────────────────────────────────────────────────


@mcp.tool()
async def list_test_runs(
    ctx: Context,
    material_id: str | None = None,
    query: str | None = None,
    limit: int = 20,
    mode: str | None = None,
    specimen_id: str | None = None,
    test_type: str | None = None,
    orientation: str | None = None,
    status: str | None = None,
    adopted: bool | None = None,
    processing: str | None = None,
    step: str | None = None,
    step_missing: str | None = None,
    workspace: str | None = None,
    commission_id: str | None = None,
    tested_from: str | None = None,
    tested_to: str | None = None,
    condition: str | None = None,
    condition_unit: str | None = None,
    condition_min: float | None = None,
    condition_max: float | None = None,
    sort: str | None = None,
    desc: bool = True,
    offset: int = 0,
) -> dict[str, Any]:
    """시험 목록 — 재료로 좁히거나 이름으로 찾는다.

    `adopted` 가 참인 시험만 「그 시험의 물성이 정해진」 것이다(ADR 0007) —
    채택 안 된 결과를 물성으로 옮기지 않는다.

    `status` 는 uploaded · parsing · parsed · failed · imported. `processing` 은 none · results(결과만,
    채택 전) · adopted, `step` · `step_missing` 은 채택 결과가 그 단계(플러그인 id)를 거쳤나 · 안
    거쳤나. 조건 범위는 `find_by_property` 처럼 단위가 필수다. 시험일은 YYYY-MM-DD, `sort` 는 열
    이름(tested_at …). 더 있으면 `next_offset` 을 `offset` 으로.
    """
    start = max(0, offset)
    got = await _get(
        ctx,
        "/test-runs",
        {
            "material_id": material_id,
            "q": query,
            "limit": max(1, min(limit, MAX_LIMIT)),
            # 아래는 **준 것만** 간다 — 안 주면 전과 같은 요청이다(VOC 42).
            "mode": mode,
            "specimen_id": specimen_id,
            "test_type_key": test_type,
            "orientation": orientation,
            "status": status,
            "adopted": None if adopted is None else ("true" if adopted else "false"),
            "processing": processing,
            "step": step,
            "step_missing": step_missing,
            "workspace": workspace,
            "commission": commission_id,
            "tested_from": tested_from,
            "tested_to": tested_to,
            "condition": condition,
            "condition_unit": condition_unit,
            "condition_min": condition_min,
            "condition_max": condition_max,
            "sort": sort,
            "desc": None if desc else "false",
            "offset": start or None,
        },
    )
    if "error" in got:
        return got
    out = {
        "total": got.get("total", 0),
        "runs": [
            {
                "id": one["id"],
                # 번호가 사람이 부르는 손잡이다(ADR 0043) — 이름은 옮기면 바뀐다.
                "code": one.get("code"),
                "name": one.get("record_name"),
                "test_type": one.get("test_type_key"),
                "status": one.get("status"),
                **({"hold_reason": one["hold_reason"]} if one.get("hold_reason") else {}),
                "adopted": bool(one.get("adopted_result_id")),
                "result_count": one.get("result_count"),
                "master_curve_count": one.get("master_curve_count"),
                **(
                    {"caveat": "읽기에 실패한 시험이다 — 값이 없다"}
                    if one.get("status") == "failed"
                    else {}
                ),
                # `similar` 로 찾았을 때 왜 걸렸나.
                **({"matched": one["matched"]} if one.get("matched") else {}),
            }
            for one in got.get("items", [])
        ],
    }
    return _paged(out, start=start, shown=len(got.get("items", [])), total=got.get("total"))


def _specimen_brief(one: Any) -> dict[str, Any] | None:
    """시편 하나를 **치수와 그 출처까지** 간추린다.

    치수는 값만 내면 안 된다 — 잰 값과 규격 공칭, 재료의 스펙 두께가 한 칸에
    섞여 있다. 어느 쪽인지 안 밝히면 받는 쪽은 전부 실측으로 읽는다.
    """
    if not isinstance(one, dict) or "error" in one:
        return None
    return {
        "id": one.get("id"),
        "code": one.get("code"),
        "name": one.get("record_name"),
        "standard": one.get("standard"),
        "orientation": one.get("orientation"),
        "sizes_si": [
            {
                "key": item.get("key"),
                "label": item.get("label"),
                "value": item.get("value"),
                # 치수 칸은 길이만이 아니다(탭 베벨각은 rad) — 전에는 전부 「m」 로 적어 0.122 rad
                # 이 0.122 m 로 나갔다(2026-11-15 전반 점검).
                "unit": item.get("si_unit") or "m",
                "dimension": item.get("dimension"),
                "source": item.get("source"),
            }
            for item in one.get("sizes") or []
        ],
    }


@mcp.tool()
async def get_statistics(
    ctx: Context,
    material_id: str,
    test_type: str | None = None,
    orientation: str | None = None,
    unique: bool = False,
) -> dict[str, Any]:
    """이 재료의 **산포** — 반복 시편을 묶어 낸 평균·표준편차·이상치.

    ## 묶음은 **시험종류 + 방향 + 시험 온도**다

    MD 와 TD, 23 °C 와 80 °C 를 한 통계로 묶으면 CV 가 크게 나오는데 그것은 **산포가 아니라
    다른 것을 섞은 것이다.** 온도는 ±2 K 로 묶고(`temperature_k`, `null` 은 미기재) 답할 때
    방향 · 온도를 함께 적어라.

    ## 값 하나만 떼어 말하지 마라

        count        몇 건인가. **1건이면 산포가 아니라 값 하나다**
        sd           표본 표준편차. 1건이면 `null` 이다 — 0 이 아니라 **없는 것**이다
        cv           변동계수. 크면 시료가 섞였는지부터 본다
        outliers     이상치 후보. 지운 값이 아니라 **의심하는 값**이다

    **채택된 결과만 들어간다.** 처리해 놓고 채택 안 한 시험은 여기 없다 —
    `skipped_unadopted` 가 그 수다. 그 수가 크면 통계가 아니라 채택이 문제다.

    `duplicate_count` 는 앞 시험과 **값이 같은 곡선**(같은 지문)을 채택한 시험 수다 — 같은 측정이
    두 번 셌을 수 있다. 사람에게 말하고, 원하면 `unique=True` 로 하나로 센다(기본은 다 센다).
    """
    got = await _get(
        ctx, f"/statistics/materials/{material_id}", {"unique": "true"} if unique else None
    )
    if isinstance(got, dict) and "error" in got:
        return got
    groups = got.get("groups", []) if isinstance(got, dict) else []
    if test_type:
        groups = [one for one in groups if one.get("test_type_key") == test_type]
    if orientation:
        groups = [one for one in groups if one.get("orientation") == orientation]
    return {
        "material": got.get("material_name") if isinstance(got, dict) else None,
        "group_count": len(groups),
        "groups": [
            {
                "test_type": one.get("test_type_key"),
                "orientation": one.get("orientation"),
                "temperature_k": one.get("temperature_k"),
                "sample_count": one.get("sample_count"),
                "skipped_unadopted": one.get("skipped_unadopted"),
                "duplicate_count": one.get("duplicate_count", 0),
                "unique": one.get("unique", False),
                "notes": one.get("notes"),
                "values_si": [
                    {
                        "key": value.get("key"),
                        "label": value.get("label"),
                        "unit": value.get("si_unit"),
                        "count": value.get("count"),
                        "mean": value.get("mean"),
                        "median": value.get("median"),
                        "sd": value.get("sample_sd"),
                        "cv": value.get("coefficient_of_variation"),
                        "min": value.get("minimum"),
                        "max": value.get("maximum"),
                        "outlier_count": len(value.get("outliers") or []),
                    }
                    for value in one.get("scalars") or []
                ],
            }
            for one in groups
        ],
        "note": (
            "채택된 결과만 들어간다. `skipped_unadopted` 가 크면 통계가 아니라 "
            "채택이 문제다 — 사람에게 그렇게 말해라."
        ),
    }


@mcp.tool()
async def get_distribution(
    ctx: Context,
    material_id: str,
    test_type: str,
    orientation: str,
    scalar_key: str | None = None,
    bootstrap: int = 200,
    temperature_k: float | str | None = None,
) -> dict[str, Any]:
    """한 항목의 **분포** — 정규·로그정규·와이블을 나란히 맞춘 것(2026-09-19).

    `get_statistics` 는 평균·표준편차까지다. 「최소 보증값을 어디에 두나」·「하위 1 %
    가 얼마인가」 는 분포를 맞춰야 답이 나오고, 화면(통계 › 분포)이 늘 보는 것을 MCP 는
    못 봤다.

        scalar_key 를 비우면   물어볼 수 있는 항목 목록과 **값 개수**를 준다 — 먼저 이것
        scalar_key 를 주면     candidates[] 세 분포 · best · empirical · observations[]

    ## 읽는 법

    **`best` 를 그대로 옮기지 마라.** 후보의 `delta_aicc` 가 2 안이면 데이터가 정한 것이
    아니라 우리가 정한 것이다 — 그때는 「셋이 비슷하다」 고 말한다. `status` 가 `ok` 가
    아닌 후보(표본 모자람·수렴 실패)는 이유(`reason`)와 함께 옮긴다. n 이 8 미만이면
    적합이 안 돌고 `empirical`(사분위)만 온다 — 그것도 답이다, 빈손이 아니다.

    `quantiles_si` 는 p01·p05·p50·p95·p99 이고 SI 다 — **네가 모수로 외삽하지 마라**, 서버가
    준 것만 옮긴다. 설계 관행은 p05 다; p01 은 n 이 작을수록 못 믿고 `notes` 가 그 경고를
    한다. 사람에게는 `si_unit` 을 보고 관행 단위로 바꿔 말한다(`convert_unit`).
    `bootstrap` 이 낮으면 p 값이 거칠다 — 기본 200 은 훑어보기용이고, 문서에 적을 값이면
    999 로 다시 부른다.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    params: dict[str, Any] = {"test_type_key": test_type, "orientation": orientation}
    # 그 방향에 시험 온도 묶음이 둘 이상이면 서버가 온도를 요구한다 — 쿼리는 K 숫자 또는 none.
    picked = _temperature_field(temperature_k)
    if picked:
        value = picked["temperature_k"]
        params["temperature_k"] = "none" if value is None else value
    if not scalar_key:
        keys = await _get(ctx, f"/statistics/materials/{resolved}/distributable", params)
        if isinstance(keys, dict) and "error" in keys:
            return keys
        return {
            "material_id": resolved,
            "test_type": test_type,
            "orientation": orientation,
            "distributable": keys if isinstance(keys, list) else [],
            "note": "scalar_key 를 골라 다시 부르세요. count 가 8 미만이면 분포 적합은 "
            "안 돌고 사분위만 옵니다.",
        }
    params.update({"scalar_key": scalar_key, "bootstrap": max(0, min(int(bootstrap), 2000))})
    got = await _get(ctx, f"/statistics/materials/{resolved}/distributions", params)
    if isinstance(got, dict) and "error" in got:
        return got
    return {
        "material_id": got.get("material_id"),
        "test_type": got.get("test_type_key"),
        "orientation": got.get("orientation"),
        "scalar": {
            "key": got.get("scalar_key"),
            "label": got.get("scalar_label"),
            "si_unit": got.get("si_unit"),
        },
        "count": got.get("count"),
        "best": got.get("best"),
        "candidates": [
            {
                "key": one.get("key"),
                "label": one.get("label"),
                "status": one.get("status"),
                "reason": one.get("reason"),
                "parameters": dict(
                    zip(one.get("parameter_names") or [], one.get("parameters") or [])
                ),
                "aicc": one.get("aicc"),
                "delta_aicc": one.get("delta_aicc"),
                "anderson_darling": one.get("anderson_darling"),
                "p_value": one.get("p_value"),
                "quantiles_si": one.get("quantiles"),
            }
            for one in got.get("candidates") or []
        ],
        "empirical": got.get("empirical"),
        "observations": [
            {
                "specimen": one.get("specimen_label"),
                "value_si": one.get("value"),
                "status": one.get("status"),
            }
            for one in got.get("observations") or []
        ],
        "notes": got.get("notes") or [],
    }


@mcp.tool()
async def spec_gap(
    ctx: Context, material_id: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """**선언한 값과 잰 값의 차이** — 차이가 큰 것이 위로(2026-09-19).

    재료에 적어 둔 값(밀시트·규격·문헌)과 시험으로 잰 값이 얼마나 갈리는가. 큰 차이는
    셋 중 하나다 — 선언이 낡았거나, 시험이 이상하거나, **단위·온도가 다른 것을 견준
    것**. 어느 쪽인지는 사람이 본다 — 너는 차이와 후보 이유를 함께 말해라.

        rows[]   material · item · declared_si(출처) · measured_mean(건수) · gap_ratio
                 gap_ratio = (잰 값 − 선언) / 선언. +0.12 면 잰 값이 12 % 크다
        unmatched_items   선언은 있는데 잰 값과 못 이은 항목 — 없는 게 아니라 안 이어진 것

    **같은 온도(±2 K)의 잰 값끼리만 견준다** — `temperature_k`(선언 점, `null` 은 상온으로 봄).
    `measured_mean_si` 가 `null` 이면 그 온도의 잰 값이 없다는 뜻이다(`unmatched` 와 다르다).
    """
    got = await _get(ctx, "/statistics/analysis/spec-gap")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got.get("rows") or [] if isinstance(got, dict) else []
    if material_id:
        resolved = await _resolve_material(ctx, material_id)
        if isinstance(resolved, dict):
            return resolved
        rows = [one for one in rows if str(one.get("material_id")) == resolved]
    out = {
        "total": len(rows),
        "shown": min(len(rows), max_limit(limit)),
        "rows": [
            {
                "material_id": one.get("material_id"),
                "material": one.get("material_name"),
                "item": one.get("item"),
                "declared_si": one.get("declared_si"),
                "declared_source": one.get("declared_source"),
                "declared_reference": one.get("declared_reference"),
                "temperature_k": one.get("temperature_k"),
                "measured_mean_si": one.get("measured_mean"),
                "measured_count": one.get("measured_count"),
                # 상온 선언에 넣은 「시험 온도 미기재」 잰 값 · 다른 온도라 뺀 잰 값의 수
                "measured_unknown_temperature": one.get("measured_unknown_temperature", 0),
                "measured_other_temperature": one.get("measured_other_temperature", 0),
                "si_unit": one.get("si_unit"),
                "gap_ratio": one.get("gap_ratio"),
            }
            for one in rows[: max_limit(limit)]
        ],
        # 백엔드의 이 목록은 보이는 모든 재료를 합친 것이고 재료 id 가 없다 — 재료 하나로 좁혔으면
        # 그 재료 것처럼 주지 않는다(2026-11-28 전반 점검).
        **(
            {"unmatched_items_scope": "보이는 모든 재료 — 이 재료만의 목록이 아니다"}
            if material_id
            else {}
        ),
        "unmatched_items": got.get("unmatched_items") or [],
        "note": "gap_ratio 가 크면 선언·시험·단위 셋 중 어느 쪽인지 사람이 본다. "
        "unmatched 는 없는 게 아니라 안 이어진 것이다.",
    }
    return _complete(out, whole=len(rows) <= max_limit(limit))


@mcp.tool()
async def spread_by_group(
    ctx: Context, scalars: list[str] | None = None, group_by: str = "family"
) -> dict[str, Any]:
    """재료군·분류별 **흩어짐** — 상자그림 한 줄씩(2026-09-19).

    「강판 인장강도가 전체적으로 얼마나 흩어지나」·「어느 분류에 이상치가 많나」.
    이상치가 곧 재시험 후보다. 사업부 축은 없다 — 흩어짐은 재료의 성질이지 누가
    쟀는가의 성질이 아니다.

        scalars    처리 스칼라 키(`yield_strength` …). 비우면 가장 많은 항목 하나.
                   고를 수 있는 것은 응답의 `scalars[]` 에 온다
        group_by   family(재료군) · category(분류)

    셀이 `null` 이면 2건 미만이라 상자를 못 그린 것이다. 값은 SI 다.
    """
    # httpx 는 목록 값을 같은 키로 되풀이해 보낸다(`scalar=a&scalar=b`).
    got = await _get(
        ctx,
        "/statistics/analysis/distribution",
        {"group_by": group_by, "scalar": scalars or None},
    )
    if isinstance(got, dict) and "error" in got:
        return got
    return {
        "group_by": got.get("group_by"),
        "selected": got.get("selected"),
        "groups": got.get("groups"),
        "scalars": got.get("scalars"),
        "skipped_unadopted": got.get("skipped_unadopted"),
    }


@mcp.tool()
async def compare_material_statistics(ctx: Context, material_ids: list[str]) -> dict[str, Any]:
    """여러 재료의 물성을 **한 표로 견준다** — 화면의 「비교」 와 같은 값.

    재료를 고를 때 묻는 물음이다: 「이 셋 중 항복강도가 가장 높고 산포가 작은
    것은」. 하나씩 `get_statistics` 로 받아 손으로 맞춰 보면 방향·시험종류를
    섞기 쉽다.

    **없는 칸은 없는 대로 온다.** 어떤 재료에 그 물성이 없으면 빈칸이고, 그것을
    0 으로 읽으면 안 된다.
    """
    if not material_ids:
        return {"error": "재료를 하나 이상 주세요."}
    got = await _get(ctx, "/statistics/analysis/compare", {"material_ids": material_ids})
    if isinstance(got, dict) and "error" in got:
        return got
    # **채택 안 한 것이 몇인지 함께 온다.** 그 수가 크면 표가 비어 보이는 이유가
    # 「값이 없다」 가 아니라 「아직 안 정했다」 다.
    return got if isinstance(got, dict) else {"error": "비교표를 읽지 못했습니다."}


def _sample_brief(one: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": one.get("id"),
        "code": one.get("code"),
        "name": one.get("record_name"),
        "alias": one.get("alias"),
        "lot_no": one.get("lot_no"),
        "manufacturer": one.get("manufacturer"),
        "production_date": one.get("production_date"),
        # **밀도도 SI(kg/m³)다**(`_density_si`) — 시료 API 의 `density` 는 표시값이라
        # 그대로 옮기면 선언 물성과 계가 갈린다(2026-09-24). 단위를 함께 싣는다.
        "density": _density_si(one)[0],
        "density_unit": _density_si(one)[1],
        "declared_count": len(one.get("declared_properties") or []),
        "specimen_count": one.get("specimen_count"),
        "test_run_count": one.get("test_run_count"),
        "adopted_count": one.get("adopted_count"),
        "note": one.get("note"),
    }


@mcp.tool()
async def list_samples(ctx: Context, material_id: str) -> dict[str, Any]:
    """재료의 **시료** — 로트·업체·생산일·시편 수·시험 수(2026-09-20).

    재료 → 시료 → 시편 → 시험에서 가운데 층이 MCP 에 없었다. 「이 재료 로트가 몇 개고
    어느 로트를 쟀나」 는 여기서만 답이 된다. 로트가 다르면 같은 재료라도 값이 다를 수
    있다 — 통계가 로트를 섞고 있으면 그 사실을 말해라.

    시료 하나를 열려면 `get_sample` — 시편 목록과 **밀시트 대조**가 거기 있다.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    got = await _get(ctx, f"/materials/{resolved}/samples")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    return {
        "material_id": resolved,
        "count": len(rows),
        "samples": [_sample_brief(one) for one in rows],
        "complete": True,
    }


@mcp.tool()
async def get_sample(ctx: Context, sample_id: str) -> dict[str, Any]:
    """시료 하나 — 시편 목록과 **밀시트 대조**(선언한 값 vs 우리가 잰 값).

    밀시트가 말한 항복강도·인장강도와 채택 결과가 낸 값을 나란히 놓는다. 차이가 크면
    밀시트가 다른 로트 것이거나 시험이 이상한 것이다 — 어느 쪽인지는 사람이 본다.
    시편의 치수와 그 출처는 `get_specimen` 에서.
    """
    one = await _get(ctx, f"/samples/{sample_id}")
    if isinstance(one, dict) and "error" in one:
        return one
    specimens = await _get(ctx, f"/samples/{sample_id}/specimens")
    mill = await _get(ctx, f"/samples/{sample_id}/mill-check")
    return {
        **_sample_brief(one),
        "material_id": one.get("material_id"),
        "declared_properties": one.get("declared_properties"),
        "specimens": [
            {
                "id": s_.get("id"),
                "code": s_.get("code"),
                "name": s_.get("record_name"),
                "orientation": s_.get("orientation"),
                "standard": s_.get("standard"),
                "test_run_count": s_.get("test_run_count"),
            }
            for s_ in (specimens if isinstance(specimens, list) else [])
        ],
        "mill_check": mill.get("rows") if isinstance(mill, dict) and "rows" in mill else [],
        # 못 읽은 칸은 빈 목록이 아니라 오류로 말한다 — 「시편 0」 으로 단정하지 않게.
        **(
            {"specimens_error": specimens["error"]}
            if isinstance(specimens, dict) and "error" in specimens
            else {}
        ),
        **({"mill_check_error": mill["error"]} if isinstance(mill, dict) and "error" in mill else {}),
    }


@mcp.tool()
async def get_specimen(ctx: Context, specimen_id: str) -> dict[str, Any]:
    """시편 하나 — **치수와 그것이 어디서 온 값인지.**

    응력은 단면적으로 나눈 값이다. 그래서 「이 값이 맞나」 를 따지려면 두께·폭을
    봐야 하는데, 전에는 MCP 로 시편에 닿을 길이 아예 없었다(실측 2026-09-11).

    ## 치수의 `source` 를 반드시 읽어라

        measured   그 시편에서 잰 값
        run        **이 시험에서** 잰 값 — 같은 시편을 여러 번 재면 이것이 맞다
        nominal    규격이 정한 공칭
        material   재료의 스펙 두께 — 판재는 이름이 곧 두께다(`SECC_-_0.8`)

    뒤의 둘은 **잰 값이 아니다.** 그대로 써도 되지만 답에 옮길 때는 그 사실을
    함께 적어라 — 압연 공차가 있어 0.8t 가 0.786 으로 나오고, 1~2% 면 응력이
    그만큼 어긋난다.

    `area_problem` 이 있으면 단면적을 못 낸 것이고, 그 시험은 응력을 못 낸다.
    그 문장에 무엇이 모자란지 적혀 있다.
    """
    got = await _get(ctx, f"/specimens/{specimen_id}")
    if isinstance(got, dict) and "error" in got:
        return got
    brief = _specimen_brief(got)
    if brief is None:
        return {"error": "시편을 읽지 못했습니다."}
    # **단면적은 따로 묻는다.** 목록에는 안 실리는 값이라(시편마다 계산이다)
    # 여기서 한 번 더 부른다 — 「왜 응력이 안 나오나」 의 답이 그 자리에 있다.
    sizes = await _get(ctx, f"/specimens/{specimen_id}/dimensions")
    if isinstance(sizes, dict) and "error" not in sizes:
        brief["area_m2"] = sizes.get("area")
        if sizes.get("area_problem"):
            brief["area_problem"] = sizes["area_problem"]
        if sizes.get("cross_section_label"):
            brief["cross_section"] = sizes["cross_section_label"]
    elif isinstance(sizes, dict):
        # 치수를 못 읽었다 — 단면적 칸이 말없이 사라지면 「단면적이 없다」 로 읽힌다(2026-11-28).
        brief["dimensions_error"] = sizes["error"]
    return {
        **brief,
        "sample": {"id": got.get("sample_id"), "name": got.get("sample_name")},
        "material": {"id": got.get("material_id"), "name": got.get("material_name")},
        "lot_no": got.get("lot_no"),
        "test_run_count": got.get("test_run_count"),
        "adopted_count": got.get("adopted_count"),
    }


@mcp.tool()
async def list_specimens(
    ctx: Context,
    material: str | None = None,
    q: str | None = None,
    standard: str | None = None,
    orientation: str | None = None,
    limit: int = 20,
    material_id: str | None = None,
    lot: str | None = None,
    thickness_gap: float | None = None,
    sort: str | None = None,
    desc: bool = True,
    offset: int = 0,
) -> dict[str, Any]:
    """시편을 **재료를 거치지 않고** 찾는다 — 규격·방향으로도 좁힌다.

    「ASTM E8/E8M 박판형 시편 전부」 처럼 시편을 가로지르는 물음에 답하는 자리다.
    규격은 시편에 붙으므로(ADR 0010) 재료에서 내려가서는 그 물음에 못 답한다.

    `material` 은 재료 이름의 일부, `q` 는 시편 이름·규격, `orientation` 은
    `MD`·`TD`·`DD`·`NA` 중 **정확히** 하나다(부분 일치로 두면 `D` 가 셋을 함께
    문다). `lot` 은 로트의 일부, `thickness_gap=0.1` 은 재료 기준 두께와 10% 이상 다른 시편.
    더 있으면 `next_offset` 을 `offset` 으로.
    """
    start = max(0, offset)
    got = await _get(
        ctx,
        "/specimens",
        {
            "material": material,
            "q": q,
            "standard": standard,
            "orientation": orientation,
            "limit": max(1, min(limit, MAX_LIMIT)),
            # 아래는 **준 것만** 간다 — 안 주면 전과 같은 요청이다(VOC 42).
            "material_id": material_id,
            "lot": lot,
            "thickness_gap": thickness_gap,
            "sort": sort,
            "desc": None if desc else "false",
            "offset": start or None,
        },
    )
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got.get("items", []) if isinstance(got, dict) else []
    out = {
        "total": got.get("total", len(rows)) if isinstance(got, dict) else len(rows),
        "specimens": [
            {
                **(_specimen_brief(one) or {}),
                "material": one.get("material_name"),
                "sample": one.get("sample_name"),
                "test_run_count": one.get("test_run_count"),
            }
            for one in rows
        ],
    }
    return _paged(out, start=start, shown=len(rows), total=out["total"])


# ── 만들기 — 재료 · 시료 · 시편 ───────────────────────────────────────────────


async def _new_terms(ctx: Context, values: dict[str, str | None]) -> dict[str, Any] | None:
    """보내려는 값 중 **기준정보에 아직 없는 것**. 전부 있으면 `None`.

    판단은 `term_gate` 에 있다(시험이 부를 수 있게) — 여기는 축 목록과 값 검색을
    가져다 그 판단에 먹인다. **정책을 못 읽어 오면 막지 않는다**: 판정은 서버가
    하고, 읽기 한 번 실패한 것이 쓰기 전체를 세우면 안 된다.
    """
    axes = await _get(ctx, "/vocabularies")
    if not isinstance(axes, list):
        return None
    policy = {str(one.get("slug")): str(one.get("entry_policy")) for one in axes}

    blocked: list[dict[str, Any]] = []
    for field, axis, text in term_gate.to_check(values, policy):
        found = await _get(ctx, f"/vocabularies/{axis}/terms", {"q": text, "limit": 5})
        items = found.get("items", []) if isinstance(found, dict) else []
        if not term_gate.is_new(text, items):
            continue
        blocked.append(
            {
                "field": field,
                "axis": axis,
                "value": text,
                # 별칭에 걸린 경우도 여기로 온다 — 「포스코(주)」 를 치면 후보에
                # 「포스코」 가 뜨고, 그 정본 표기로 다시 부르면 된다.
                "candidates": term_gate.candidates(items),
            }
        )
    if not blocked:
        return None
    # **누구에게 부탁할지 이름으로.** 못 읽어 오면 이름 없이 간다 — 거절 자체를 세우지 않는다.
    stewards = await _get(ctx, "/ownership/stewards")
    names = (
        [str(one.get("display_name")) for one in stewards]
        if isinstance(stewards, list)
        else []
    )
    return term_gate.refusal(blocked, names)


@mcp.tool()
async def create_material(
    ctx: Context,
    family: str,
    category: str,
    grade: str,
    details: str | None = None,
    spec_thickness_mm: float | None = None,
    alias: str | None = None,
    note: str | None = None,
    workspace_slug: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """재료를 등록한다. **기존 분류·등급으로만** — 기본은 미리보기다.

    ## 먼저 찾아본다

    **`search_materials` 로 없는 것을 확인하고 온다.** 같은 실물이 두 줄 되는 것이
    이 화면에서 가장 흔한 사고다(`SGARC440` / `SGARC 440`). 미리보기가 비슷한
    이름(`similar`)을 함께 주니 **그것을 사람에게 그대로 보여 주고 물어라** —
    하나라도 있으면 새로 만들기 전에 사람이 판단할 일이다.

    ## 새 등급은 먼저 세우고 온다

    `family`·`category`·`grade` 는 기준정보에 **이미 있는 값**이어야 한다. 없으면
    비슷한 값을 후보로 돌려주고 아무것도 안 만든다(ADR 0032). 후보에 같은 것이 없고
    사람이 「새 등급이 맞다」 고 하면 `create_vocabulary_term` 으로 세운 뒤 다시 부른다
    (ADR 0061) — 지어낸 등급 하나가 그 뒤의 검색·통계를 가른다.

    ## 이름은 서버가 짓는다

    `record_name` 은 등급·상세·두께로 서버가 조립한다(ADR 0004). 손으로 적는 칸이
    아니다. 미리보기가 **무슨 이름이 될지**와 **이미 쓰이는 이름인지**(`name_taken`)를
    말해 준다.

        spec_thickness_mm   **mm 다.** 1.0T 면 1.0 (SI 가 아니다 — 이름에 단위가 있다)
        details             같은 등급을 가르는 말(도금·조질). 없으면 비운다
        workspace_slug      생략하면 내 소속 부서

    시료·시편은 따로 만든다(`create_sample` → `create_specimen`).
    """
    blocked = await _new_terms(
        ctx, {"family": family, "category": category, "grade": grade}
    )
    if blocked:
        return blocked

    body: dict[str, Any] = {
        "family": family,
        "category": category,
        "grade": grade,
        "details": details,
        "spec_thickness": spec_thickness_mm,
        "spec_thickness_unit": "mm",
        "alias": alias,
        "note": note,
        "workspace_slug": workspace_slug,
    }

    if dry_run:
        # **이름과 닮은 이름을 서버에 묻는다.** 화면의 등록 폼이 입력 중에 부르는
        # 것과 같은 자리라, 여기서 다시 계산하면 두 이름이 갈라진다.
        path = "/materials/preview-name"
        if workspace_slug:
            path = f"{path}?workspace_slug={workspace_slug}"
        preview = await _send(
            ctx,
            "POST",
            path,
            {
                "grade": grade,
                "details": details,
                "spec_thickness": spec_thickness_mm,
                "spec_thickness_unit": "mm",
            },
        )
        if isinstance(preview, dict) and "error" in preview:
            return preview
        similar = preview.get("similar") or []
        return {
            "dry_run": True,
            "will_create": body,
            "record_name": preview.get("record_name"),
            "name_taken": preview.get("taken"),
            "similar": similar,
            "note": (
                "**이미 있는 이름입니다** — 그 재료를 쓰세요. 그래도 만들어야 하는 "
                "이유가 있으면 사람에게 확인하세요."
                if preview.get("taken")
                else (
                    "비슷한 이름이 있습니다 — 사람에게 보여 주고 같은 것인지 물어본 "
                    "뒤에 만드세요."
                    if similar
                    else "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
                )
            ),
        }

    made = await _send(ctx, "POST", "/materials", body)
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        **made,
        "note": f"만들었습니다. 사람에게 /materials/{made.get('id')} 를 보여 주세요. "
        f"시료(로트)는 create_sample 로 이어서 만듭니다.",
    }


@mcp.tool()
async def create_sample(
    ctx: Context,
    material_id: str,
    lot_no: str | None = None,
    manufacturer: str | None = None,
    distributor: str | None = None,
    primary_vendor: str | None = None,
    sales_type: str | None = None,
    production_date: str | None = None,
    density_kg_m3: float | None = None,
    alias: str | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """시료(로트)를 재료 밑에 만든다. **기본은 미리보기다.**

    시료는 「그 재료를 실제로 받은 한 덩어리」 다 — 로트가 다르면 같은 재료라도
    값이 다르다. 그래서 시험은 시료에 매달린다.

    **로트번호는 용어가 아니라 매번 새것이다** — 아무 글자나 적어도 된다. 반면
    제조사·유통사·주 벤더·판매 유형은 **기준정보**라, 목록에 없는 값이면 만들지
    않고 후보를 준다(ADR 0032).

        material_id      이름 · 재료 번호도 된다 — 정확히 같지 않으면 후보로 되묻는다
        production_date  YYYY-MM-DD
        density_kg_m3    **kg/m³ 다.** 강이면 7850 (화면은 tonne/mm³ 로 보여 준다)

    이미 있는 로트인지 먼저 본다: `list_samples(material_id)`.
    """
    resolved = await _resolve_material(ctx, material_id, write=True)
    if isinstance(resolved, dict):
        return resolved

    blocked = await _new_terms(
        ctx,
        {
            "manufacturer": manufacturer,
            "distributor": distributor,
            "primary_vendor": primary_vendor,
            "sales_type": sales_type,
        },
    )
    if blocked:
        return blocked

    body: dict[str, Any] = {
        "lot_no": lot_no,
        "alias": alias,
        "manufacturer": manufacturer,
        "distributor": distributor,
        "primary_vendor": primary_vendor,
        "sales_type": sales_type,
        "production_date": production_date,
        "density": density_kg_m3,
        "density_unit": "kg/m3",
        "note": note,
    }

    if dry_run:
        seen = await _get(ctx, f"/materials/{resolved}/samples")
        if isinstance(seen, dict) and "error" in seen:
            # 기존 시료를 못 읽으면 멈춘다 — 「같은 로트 없음」 으로 답하면 로트가 두 줄 된다.
            return {"error": f"기존 시료를 읽지 못했습니다 — {seen['error']}"}
        rows = seen if isinstance(seen, list) else []
        same = [
            _sample_brief(one)
            for one in rows
            if lot_no and str(one.get("lot_no") or "").strip().lower() == lot_no.strip().lower()
        ]
        return {
            "dry_run": True,
            "material_id": resolved,
            "will_create": body,
            "existing_samples": len(rows),
            "same_lot": same,
            "note": (
                "**같은 로트번호의 시료가 이미 있습니다** — 그것을 쓰세요."
                if same
                else "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
            ),
        }

    made = await _send(ctx, "POST", f"/materials/{resolved}/samples", body)
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        **_sample_brief(made),
        "material_id": resolved,
        "note": "만들었습니다. 시편은 create_specimen 으로 이어서 만듭니다.",
    }


@mcp.tool()
async def create_specimen(
    ctx: Context,
    sample_id: str,
    orientation: str = "NA",
    standard: str | None = None,
    thickness_mm: float | None = None,
    width_mm: float | None = None,
    gauge_length_mm: float | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """시편을 시료 밑에 만든다 — **자른 조각 하나.** 기본은 미리보기다.

    시험 하나가 시편 하나에 매달린다. 응력은 단면적으로 나눈 값이라 **치수가
    곧 값의 근거**다 — 두께·폭을 지어 적지 마라. 모르면 비우고, 시험을 올릴 때
    파일이나 사람이 채우게 둔다.

        orientation       MD · TD · DD · NA 중 하나(압연 방향 기준). 모르면 NA
        standard          시편 규격(ASTM E8/E8M …). **기준정보다** — 없는 값이면 후보를 준다
        thickness_mm ·
        width_mm ·
        gauge_length_mm   **mm 다.** 규격이 정하는 값이면 규격에서 온다 —
                          `list_specimens(standard=…)` 로 같은 규격의 시편을 먼저 보라.
                          **조회 응답(`sizes_si`)은 m 다** — 옮길 때 1000 을 곱한다

    번호(`MD_03` 의 03)는 **방향별로 서버가 이어서 매긴다.** 손으로 적는 칸이 아니다.
    시료 id 는 `list_samples(material_id)` · `get_sample` 에서 온다.
    """
    blocked = await _new_terms(ctx, {"standard": standard})
    if blocked:
        return blocked

    body: dict[str, Any] = {
        "orientation": orientation,
        "standard": standard,
        "thickness": thickness_mm,
        "width": width_mm,
        "gauge_length": gauge_length_mm,
        "length_unit": "mm",
        "note": note,
    }
    # **막지 않고 말한다** — 얇은 필름은 정말 µm 다. 보내는 본문은 그대로다.
    warnings = _mm_warnings(
        {
            "thickness_mm": thickness_mm,
            "width_mm": width_mm,
            "gauge_length_mm": gauge_length_mm,
        }
    )
    warned = {"warnings": warnings} if warnings else {}

    if dry_run:
        seen = await _get(ctx, f"/samples/{sample_id}/specimens")
        if isinstance(seen, dict) and "error" in seen:
            return seen
        rows = seen if isinstance(seen, list) else []
        return {
            "dry_run": True,
            "sample_id": sample_id,
            "will_create": body,
            **warned,
            "existing_specimens": [
                {
                    "id": one.get("id"),
                    "name": one.get("record_name"),
                    "orientation": one.get("orientation"),
                    "standard": one.get("standard"),
                }
                for one in rows
            ],
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 번호는 서버가 "
            "이 방향의 다음 번호로 매깁니다.",
        }

    made = await _send(ctx, "POST", f"/samples/{sample_id}/specimens", body)
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        **(_specimen_brief(made) or {}),
        "sample_id": sample_id,
        **warned,
        "note": "만들었습니다. 시험 파일은 upload_test_run 으로 이 시편에 올립니다.",
    }


#: 이 아래(mm)면 m 값을 옮긴 것 같다 — 칸마다 다르다. 두께는 필름이 µm 라 0.1, 폭 · 게이지
#: 길이는 1 mm 아래인 시편이 사실상 없어 1(게이지 200 mm 를 `0.2` 로 옮긴 것을 잡는다).
_MM_FLOOR = {"thickness_mm": 0.1}
_MM_FLOOR_DEFAULT = 1.0


def _mm_warnings(sizes: dict[str, float | None]) -> list[str]:
    """mm 로 받는 치수 중 **m 값을 옮긴 것 같은 것**(칸마다 문턱 `_MM_FLOOR`).

    조회 응답은 SI(m)라 30 mm 시편이 `0.03` 으로 보인다 — 그것을 `thickness_mm=0.03` 으로
    옮기면 30 µm 가 되어 한 칸만으로도 단면적이 1000 배 작다(VOC 41c 와 같은 꼴, 2026-11-14).
    얇은 필름은 정말 µm 일 수 있어 막지 않는다.
    """
    return [
        f"{name}={value} 은 {value} mm({value * 1000:g} µm)입니다 — 조회 응답의 m 값을 옮긴 "
        "것이면 1000 을 곱하세요."
        for name, value in sizes.items()
        if value is not None and 0 < value < _MM_FLOOR.get(name, _MM_FLOOR_DEFAULT)
    ]


async def _vocabulary(ctx: Context, vocabulary: str) -> dict[str, Any]:
    """기준정보 축 — slug 나 이름(Grade · 제조사 …)을 받아 준다."""
    axes = await _get(ctx, "/vocabularies")
    if not isinstance(axes, list):
        return {"error": "기준정보 축 목록을 읽지 못했습니다."}
    needle = str(vocabulary).strip().lower()
    found = [
        one
        for one in axes
        if str(one.get("slug", "")).lower() == needle or str(one.get("label", "")).lower() == needle
    ]
    if len(found) != 1:
        return {
            "error": f"그런 기준정보 축이 없습니다: {vocabulary}",
            "vocabularies": [{"slug": one.get("slug"), "label": one.get("label")} for one in axes],
        }
    return found[0]


async def _term_matches(ctx: Context, slug: str, value: str) -> list[dict[str, Any]]:
    found = await _get(ctx, f"/vocabularies/{slug}/terms", {"q": value, "limit": 8})
    return found.get("items", []) if isinstance(found, dict) else []


@mcp.tool()
async def create_vocabulary_term(
    ctx: Context,
    vocabulary: str,
    value: str,
    parent_value: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """기준정보에 **새 값**을 세운다 — Family · Category · Grade · 제조사 · 시편 규격 ….

    등록 도구가 「기준정보에 없는 값」 으로 멈췄을 때 온다. 미리보기의 비슷한 값(`similar`)을
    **사람에게 보이고 「새 값이 맞다」 를 들은 뒤에만** `dry_run=False` — 같은 실물의 다른
    표기면 `add_vocabulary_alias`. 지어낸 등급 하나가 검색 · 통계 · 카드를 가른다.
    계층 축은 `parent_value`(Category ← Family …). 통제 축은 자료 관리자만(서버가 판정).
    """
    axis = await _vocabulary(ctx, vocabulary)
    if "error" in axis:
        return axis
    slug = str(axis.get("slug"))
    text = value.strip()
    if not text:
        return {"error": "값이 비어 있습니다."}
    matches = await _term_matches(ctx, slug, text)
    if not term_gate.is_new(text, matches):
        same = next(one for one in matches if str(one.get("value", "")).strip().lower() == text.lower())
        return {"exists": True, "term": same, "note": "이미 있는 값입니다 — 그 표기로 쓰세요."}
    if axis.get("parent_slug") and not parent_value:
        return {
            "error": f"'{axis.get('label')}' 는 위 값({axis.get('parent_slug')})을 함께 줘야 계층에 들어갑니다.",
            "similar": term_gate.candidates(matches),
        }
    if dry_run:
        return {
            "dry_run": True,
            "vocabulary": {"slug": slug, "label": axis.get("label"), "entry_policy": axis.get("entry_policy")},
            "will_create": {"value": text, "parent_value": parent_value},
            "similar": term_gate.candidates(matches),
            "note": "비슷한 값(similar)을 사람에게 보이고 「새 값이 맞다」 를 들은 뒤 dry_run=False 로 "
            "다시 부르세요. 같은 실물이면 그 값을 쓰거나 별칭을 다세요.",
        }
    made = await _send(
        ctx, "POST", f"/vocabularies/{slug}/terms", {"value": text, "parent_value": parent_value}
    )
    if isinstance(made, dict) and "error" in made:
        return made
    return {"term": made, "note": "세웠습니다. 이제 이 표기로 등록 도구를 다시 부르세요."}


@mcp.tool()
async def add_vocabulary_alias(
    ctx: Context, vocabulary: str, value: str, alias: str, dry_run: bool = True
) -> dict[str, Any]:
    """기준정보 값에 **별칭**을 단다 — 「포스코(주)」 를 쳐도 「포스코」 로 찾아지게.

    새 값을 세우는 대신 쓰는 길이다: 같은 실물의 다른 표기면 별칭이 맞다. 별칭은 검색 ·
    등록 피커 · BOM 매칭이 정본 값으로 이끈다. **시스템 관리자만** 단다(서버가 판정).
    기본이 미리보기 — 지금 달린 별칭을 함께 준다.
    """
    axis = await _vocabulary(ctx, vocabulary)
    if "error" in axis:
        return axis
    slug = str(axis.get("slug"))
    matches = await _term_matches(ctx, slug, value.strip())
    term = next(
        (one for one in matches if str(one.get("value", "")).strip().lower() == value.strip().lower()),
        None,
    )
    if term is None:
        return {"error": f"그런 값이 없습니다: {value}", "similar": term_gate.candidates(matches)}
    current = await _get(ctx, f"/vocabularies/{slug}/terms/{term['id']}/aliases")
    if dry_run:
        return {
            "dry_run": True,
            "term": {"id": term.get("id"), "value": term.get("value")},
            "aliases": current if isinstance(current, list) else [],
            "will_add": alias,
            "note": "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    made = await _send(
        ctx, "POST", f"/vocabularies/{slug}/terms/{term['id']}/aliases", {"alias": alias}
    )
    if isinstance(made, dict) and "error" in made:
        return made
    return {"alias": made, "note": "별칭을 달았습니다."}


#: 표로 넣는 시험 수 — 서버 상한(첫 줄 포함 1,000줄)에 맞춘다.
IMPORT_MAX_ROWS = 999


@mcp.tool()
async def import_test_summaries(
    ctx: Context,
    sample_id: str,
    test_type: str,
    columns: list[str],
    rows: list[list[Any]],
    create_missing_specimens: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """**요약값 표로 시험을 넣는다** — 곡선 없이 보고서 · 데이터시트의 값(화면의 「표로 시험 입력」).

    한 줄이 시험 하나다. `columns` 는 열 이름: `시편`(필수 — 그 시료의 시편 이름 · 번호) ·
    `방향` · `원본 파일명`, 그 시험 종류의 **조건**(이름은 `list_condition_fields(test_type)`),
    나머지는 요약값이다. **숫자 열은 이름에 단위를 붙인다**(`항복강도 (MPa)`) — 서버가 SI 로
    바꾼다. 요약값은 열 이름이 곧 저장 키라 피로는 `cycles_to_failure` · `runout`, 크리프는
    `min_creep_rate (1/s)` 를 그대로 쓴다(바꾸면 S-N · 크리프 식 묶음이 그 시험을 못 본다).
    `create_missing_specimens` 는 표에 있고 시료에 없는 시편을 만든다(오타가 유령 시편이 된다).

    기본이 미리보기 — 줄마다 `new` · `existing` · `rejected` 와 이유를 사람에게 보이고 확인받은
    뒤 `dry_run=False`.
    """
    if not columns:
        return {"error": "columns 가 비었습니다 — 첫 열은 `시편` 입니다."}
    if not rows:
        return {"error": "rows 가 비었습니다."}
    if len(rows) > IMPORT_MAX_ROWS:
        return {"error": f"한 번에 {IMPORT_MAX_ROWS}줄까지입니다 — 나눠서 부르세요."}
    bad = [index for index, row in enumerate(rows) if len(row) != len(columns)]
    if bad:
        return {
            "error": f"열 수가 다른 줄이 있습니다(열 {len(columns)}개): {bad[:10]}번째 줄",
        }

    def _cell(value: Any) -> str:
        return "" if value is None else str(value).replace("\t", " ").replace("\n", " ")

    body = {
        "sample_id": sample_id,
        "test_type": test_type,
        "values": ["\t".join(_cell(one) for one in columns)]
        + ["\t".join(_cell(one) for one in row) for row in rows],
        "create_missing": bool(create_missing_specimens),
    }
    if dry_run:
        got = await _send(ctx, "POST", "/test-runs/import/preview", body)
    else:
        got = await _send(ctx, "POST", "/test-runs/import", body)
    if isinstance(got, dict) and "error" in got:
        return got
    items = got.get("items") or []
    out: dict[str, Any] = {
        **({"dry_run": True} if dry_run else {}),
        "created": got.get("created"),
        "existing": got.get("existing"),
        "skipped": got.get("skipped"),
        "rejected": got.get("rejected"),
        "specimens_created": got.get("specimens_created"),
        "items": [
            {
                "specimen": one.get("specimen"),
                "status": one.get("status"),
                "run": one.get("run"),
                "conditions": one.get("conditions"),
                "summaries": one.get("summaries"),
                **({"reason": one.get("reason")} if one.get("reason") else {}),
                **({"warnings": one.get("warnings")} if one.get("warnings") else {}),
                **({"creates_specimen": True} if one.get("creates_specimen") else {}),
            }
            for one in items[:100]
        ],
        "note": (
            "이 표를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
            if dry_run
            else "넣었습니다. 만든 시험은 list_test_runs 로 본다."
        ),
    }
    return _complete(out, whole=len(items) <= 100)


#: MCP 로 나르는 시험 파일의 상한. 대화로 실어 나르는 것이라 서버 상한(시험 종류마다,
#: 기본 50MB)보다 작게 둔다 — 큰 파일은 장비의 수집 에이전트(수집함 → `assign_inbox_item`)로.
UPLOAD_MAX_BYTES = 10 * 1024 * 1024


async def _formats_for(ctx: Context, test_type: str) -> list[dict[str, Any]] | dict[str, Any]:
    """이 시험 종류를 읽는 형식 — **쓰는 중인 것만**, 서버가 준 차례(우선순위 높은 것부터).

    올리기 · 다시 읽기 미리보기가 함께 쓴다(2026-10-20). 전에는 `profile_key` 를 받아 놓고 고를
    목록을 볼 도구가 없었다 — 틀린 key 는 실제 올리기에서야 422 로 드러났다.
    """
    found = await _get(ctx, "/formats", {"test_type": test_type})
    if isinstance(found, dict):
        return found
    return [
        {
            "key": one.get("key"),
            "label": one.get("label"),
            "priority": one.get("priority"),
            "workspace": one.get("owner_workspace_name"),
        }
        for one in found or []
        if one.get("is_active")
    ]


@mcp.tool()
async def upload_test_run(
    ctx: Context,
    specimen_id: str,
    test_type: str,
    filename: str,
    content: str | None = None,
    content_base64: str | None = None,
    conditions: dict[str, Any] | None = None,
    condition_units: dict[str, str] | None = None,
    instrument: str | None = None,
    operator: str | None = None,
    tested_at: str | None = None,
    note: str | None = None,
    profile_key: str | None = None,
    curve_origin: str = "measured",
    dry_run: bool = True,
) -> dict[str, Any]:
    """장비 원본 파일 하나를 **시편에 시험으로 올린다** — 서버가 읽어 곡선을 만든다.

    글 파일(CSV · TXT · JSON · MTET)은 `content`, 바이너리(.tra 등)는 `content_base64`.
    `filename` 의 확장자를 지켜라 — 읽는 법이 그것으로 정해진다. 10MB 까지(더 크면 수집
    에이전트 → `assign_inbox_item`). **시편을 짐작하지 마라** — 확정 못 하면 사람에게 묻는다.
    `conditions` 키는 `list_condition_fields`, 단위는 `condition_units` 에(SI 로 바꾸지 마라).
    `profile_key` 는 읽을 형식을 고정한다(비우면 지문으로 자동). **잰 곡선이 아니면 `curve_origin`**
    (`deck_restored` 덱 카드에서 복원 · `digitized` 그림에서 읽음 · `synthetic`) — 안 적으면 실측이 된다.

    기본이 미리보기(시편 · 종류 · 크기 · 첫 줄 · 빠진 필수 조건) — 사람에게 보이고 확인받은 뒤
    `dry_run=False`. 읽기는 뒤에서 돈다 — 잠시 뒤 `get_test_run` 의 상태(parsed · failed)를 본다.
    """
    if (content is None) == (content_base64 is None):
        return {"error": "content 나 content_base64 중 하나만 주세요."}
    if content is not None:
        data = content.encode("utf-8")
    else:
        try:
            data = base64.b64decode(content_base64 or "", validate=True)
        except (binascii.Error, ValueError):
            return {"error": "content_base64 를 풀지 못했습니다 — base64 가 맞는지 보세요."}
    if not data:
        return {"error": "파일 내용이 비어 있습니다."}
    if len(data) > UPLOAD_MAX_BYTES:
        return {
            "error": f"파일이 {len(data) / 1024 / 1024:.1f}MB 입니다 — MCP 로는 10MB 까지만 나릅니다.",
            "hint": "장비 PC 의 수집 에이전트로 올리고 assign_inbox_item 으로 붙이세요.",
        }

    specimen = await _get(ctx, f"/specimens/{specimen_id}")
    if not isinstance(specimen, dict) or "error" in specimen:
        return specimen if isinstance(specimen, dict) else {"error": "시편을 읽지 못했습니다."}
    types = await _get(ctx, "/test-types")
    if isinstance(types, dict) and "error" in types:
        return types
    kind = next((one for one in types or [] if one.get("key") == test_type), None)
    if kind is None:
        return {
            "error": f"그런 시험 종류가 없습니다: {test_type}",
            "test_types": [one.get("key") for one in types or []],
        }
    limit = int(kind.get("max_upload_bytes_effective") or UPLOAD_MAX_BYTES)
    if len(data) > limit:
        return {"error": f"이 시험 종류는 {limit // 1024 // 1024}MB 까지 받습니다."}
    given = set((conditions or {}).keys())
    missing = [
        one.get("key")
        for one in kind.get("conditions") or []
        if one.get("is_required") and one.get("key") not in given
    ]
    formats = await _formats_for(ctx, test_type)
    if isinstance(formats, dict):
        return formats
    if profile_key and profile_key not in {one["key"] for one in formats}:
        return {
            "error": f"이 시험 종류로 쓸 수 있는 형식이 아닙니다: {profile_key}",
            "formats": formats,
        }

    form: dict[str, Any] = {
        "specimen_id": specimen.get("id") or specimen_id,
        "test_type": test_type,
        "conditions": json.dumps(conditions or {}, ensure_ascii=False),
        "condition_units": json.dumps(condition_units or {}, ensure_ascii=False),
        "instrument": instrument,
        "operator": operator,
        "tested_at": tested_at,
        "note": note,
        "profile_key": profile_key,
        "curve_origin": curve_origin,
    }
    form = {key: value for key, value in form.items() if value is not None}

    if dry_run:
        head: list[str] = []
        if content is not None:
            head = content.splitlines()[:5]
        return {
            "dry_run": True,
            "specimen": _specimen_brief(specimen),
            "test_type": {"key": kind.get("key"), "label": kind.get("label")},
            "file": {"name": filename, "bytes": len(data), "first_lines": head},
            "conditions": conditions or {},
            "condition_units": condition_units or {},
            "profile_key": profile_key or "자동",
            "curve_origin": curve_origin,
            # 고를 수 있는 형식 — 둘 이상이면 자동이 그중 우선순위 높은 것을 고른다.
            "formats": formats,
            **({"missing_required_conditions": missing} if missing else {}),
            "note": "이 미리보기를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    made = await _send(
        ctx,
        "POST",
        "/test-runs",
        form,
        files={"file": (filename, data, "application/octet-stream")},
    )
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        "id": made.get("id"),
        "record_name": made.get("record_name"),
        "status": made.get("status"),
        "note": (
            f"올렸습니다(/test-runs/{made.get('id')}). 읽기는 뒤에서 돕니다 — 잠시 뒤 "
            "get_test_run 으로 status 가 parsed 인지 봅니다. failed 면 parse_error 를 사람에게 "
            "옮기고 형식 정의를 확인하세요."
        ),
    }


@mcp.tool()
async def reparse_test_run(
    ctx: Context, test_run_id: str, profile_key: str | None = None, dry_run: bool = True
) -> dict[str, Any]:
    """시험을 **원본 파일에서 다시 읽는다** — 읽기 실패나 자동이 고른 형식이 틀렸을 때.

    `profile_key` 를 주면 그 형식으로 고정, `"auto"` 면 고정을 풀고 자동, 안 주면 지금 정한
    대로. 미리보기가 형식 목록 · 지금 고정 · 읽기 오류를 보인다 — 사람에게 확인받은 뒤
    `dry_run=False`.
    """
    run = await _get(ctx, f"/test-runs/{test_run_id}")
    if not isinstance(run, dict) or "error" in run:
        return run if isinstance(run, dict) else {"error": "시험을 읽지 못했습니다."}
    formats = await _formats_for(ctx, str(run.get("test_type_key")))
    if isinstance(formats, dict):
        return formats
    unpin = profile_key == "auto"
    if profile_key and not unpin and profile_key not in {one["key"] for one in formats}:
        return {
            "error": f"이 시험 종류로 쓸 수 있는 형식이 아닙니다: {profile_key}",
            "formats": formats,
        }
    pinned = run.get("parse_profile_key")
    if dry_run:
        return {
            "dry_run": True,
            "test_run": {
                "id": run.get("id"),
                "record_name": run.get("record_name"),
                "status": run.get("status"),
                "read_with": run.get("parser_version"),
            },
            "parse_error": run.get("parse_error"),
            "warnings": (run.get("warnings") or [])[:10],
            "pinned": pinned or "자동",
            "will_read_with": (
                "자동(고정 풀기)" if unpin else profile_key or f"{pinned or '자동'}(그대로)"
            ),
            "formats": formats,
            "note": "이 미리보기를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    # **안 보낸 것과 비운 것이 다르다**(`ReparseRequest`) — 안 보내면 지금 고정 그대로, null 이면
    # 고정을 푼다.
    body: dict[str, Any] = (
        {"profile_key": None} if unpin else {"profile_key": profile_key} if profile_key else {}
    )
    done = await _send(ctx, "POST", f"/test-runs/{test_run_id}/reparse", body)
    if isinstance(done, dict) and "error" in done:
        return done
    return {
        **done,
        "note": "다시 읽기는 뒤에서 돈다 — 잠시 뒤 get_test_run 으로 status · parse_error 를 본다.",
    }


@mcp.tool()
async def get_test_run(ctx: Context, test_run_id: str) -> dict[str, Any]:
    """시험 하나 — 조건과 **채택된 처리 결과의 물성값**.

    처리 결과가 여럿이면 **채택된 것만** 값으로 옮긴다 — 나머지는 「시험해 본
    것」이지 「결론」이 아니다. 곡선 점은 안 낸다(수천 점이다).
    """
    resolved = await _resolve_run(ctx, test_run_id)
    if isinstance(resolved, dict):
        return resolved
    test_run_id = resolved
    run = await _get(ctx, f"/test-runs/{test_run_id}")
    if "error" in run:
        return run
    # **시편을 함께 낸다.** 응력은 단면적으로 나눈 값이라 「이 값이 무엇으로
    # 나왔나」 에 답하려면 두께·폭을 알아야 하는데, 시험만 봐서는 시편 식별자도
    # 안 보였다(실측 2026-09-11: MCP 로는 시료·시편 층이 통째로 안 보였다).
    specimen = None
    if run.get("specimen_id"):
        specimen = _specimen_brief(await _get(ctx, f"/specimens/{run['specimen_id']}"))
    results = await _get(ctx, "/processing/results", {"test_run_id": test_run_id})
    summary = [
        {
            "key": one.get("key"),
            "label": one.get("label"),
            "value": one.get("value"),
            **({"text": one["text"]} if one.get("text") else {}),
            "unit": one.get("si_unit"),
            "source": one.get("source"),
        }
        for one in (run.get("summary") or [])[:40]
    ]
    scalars: list[dict[str, Any]] = []
    adopted_label = None
    adopted_result_id = None
    if isinstance(results, list):
        for one in results:
            if not one.get("is_adopted"):
                continue
            adopted_label = one.get("recipe_label") or one.get("recipe_key")
            adopted_result_id = one.get("id")
            for value in one.get("scalars", []):
                scalars.append(
                    {
                        "key": value.get("key"),
                        "label": value.get("label"),
                        "value": value.get("value"),
                        "unit": value.get("si_unit"),
                        # **시험의 곡선 출처 그대로**(2026-11-17, ADR 0096) — 전에는 고정으로
                        # measured 였다. 덱에서 복원한 곡선도 실측으로 나갔다.
                        "origin": run.get("curve_origin") or "measured",
                    }
                )
    return {
        "id": run["id"],
        "code": run.get("code"),
        "name": run.get("record_name"),
        "test_type": run.get("test_type_key"),
        "status": run.get("status"),
        # 읽기 실패의 이유 · 읽기 경고(형식 후보가 여럿이었다 등) — 사람에게 옮길 것.
        **({"parse_error": run["parse_error"]} if run.get("parse_error") else {}),
        **({"warnings": run["warnings"]} if run.get("warnings") else {}),
        # **물성 사용 보류**(VOC 60) — 채택 · 카드에 못 쓰고 통계에서 빠진다. 사유를 사람에게 옮겨라.
        **(
            {"hold": {"reason": run["hold_reason"], "by": run.get("held_by")}}
            if run.get("hold_reason")
            else {}
        ),
        "conditions": run.get("conditions"),
        "material_id": run.get("material_id"),
        **({"specimen": specimen} if specimen else {}),
        "curve_origin": run.get("curve_origin") or "measured",
        **(
            {
                "origin_caveat": f"곡선 출처가 「{run.get('curve_origin_label')}」 다 — 이 시험의 "
                "값은 실측이 아니다. 사람에게 그렇게 전해라(curve_quality 로 모양도 본다)."
            }
            if (run.get("curve_origin") or "measured") != "measured"
            else {}
        ),
        "adopted_recipe": adopted_label,
        # `preview_formula(result_id=…)` 가 받는 손잡이 — 식을 실제 곡선에 돌려 볼 때.
        "adopted_result_id": adopted_result_id,
        "measured_values_si": scalars,
        # **장비 · 표가 준 요약값**(2026-11-28 전반 점검) — 표로 넣은 시험(`imported`)은 값이 여기에만
        # 있고 묶음 · 카드가 이것을 쓴다. 전에는 버리고 「물성이 정해지지 않았다」 고 답했다.
        **({"summary_values_si": summary} if summary else {}),
        **(
            # **못 읽은 것과 없는 것은 다르다**(2026-11-15 전반 점검) — 결과 읽기가 실패해도
            # 「채택 결과가 없다」 고 답했다.
            {"results_error": results["error"], "caveat": "처리 결과를 읽지 못했다 — 「없다」 가 아니다"}
            if isinstance(results, dict) and "error" in results
            else {
                "caveat": "표로 넣은 시험이다 — 처리 결과가 없고 값은 summary_values_si 의 요약값이다"
            }
            if not scalars and summary and run.get("status") == "imported"
            else {"caveat": "채택된 처리 결과가 없다 — 이 시험의 물성은 아직 정해지지 않았다"}
            if not scalars
            else {}
        ),
    }


@mcp.tool()
async def curve_quality(
    ctx: Context, test_run_id: str, result_id: str | None = None
) -> dict[str, Any]:
    """시험 곡선이 **잰 곡선처럼 생겼나** — 출처 · 첫 점 응력 · 꺾임 · 초기/꺾임 뒤 기울기 대 영률.

    덱 카드(소성 표)에서 복원한 곡선이 시험으로 들어와 실측처럼 쓰인 일이 있다. `curve_origin` 은
    사람이 적은 출처, `shape` 은 곡선 모양이 말하는 것이다(`nominal` 공칭 곡선 · `plastic_table`
    항복에서 시작 · `rebuilt` 표에서 다시 만듦). 둘이 어긋나면 `agreement` 경고 — 사람에게 전하고
    출처를 고칠지 묻는다. 막지 않는다. 기준값은 잠정이다.
    """
    resolved = await _resolve_run(ctx, test_run_id)
    if isinstance(resolved, dict):
        return resolved
    params = {"result_id": result_id} if result_id else None
    return await _get(ctx, f"/processing/test-runs/{resolved}/curve-quality", params)


@mcp.tool()
async def get_card(ctx: Context, card_id: str) -> dict[str, Any]:
    """물성 카드 하나 — **덱에 실릴 값 그대로.**

    블록(`elastic`·`table`·`hardening`·`thermal` …)의 값이 SI 로 들어 있다.
    소성 표는 점이 많아 **개수와 앞뒤 몇 점만** 낸다.

    `caveat` 를 반드시 함께 전한다 — 초안 카드나 합성 소성 표를 확정된 실측처럼
    옮기면 그 값으로 해석이 돌아간다. `card_id` 에 카드 번호(`C-` 여섯 자리)나 이름을 줘도 된다.
    """
    found = await _resolve_card(ctx, card_id)
    if isinstance(found, dict):
        return found
    card = await _get(ctx, f"/fitting/cards/{found}")
    if "error" in card:
        return card
    blocks: dict[str, Any] = {}
    for name, payload in (card.get("blocks") or {}).items():
        if not isinstance(payload, dict):
            continue
        one: dict[str, Any] = {}
        if payload.get("values"):
            one["values_si"] = payload["values"]
        rows = payload.get("rows") or []
        if rows:
            # **표는 통째로 안 낸다.** 수천 점이면 대화가 그것으로 찬다.
            one["rows"] = {
                "count": len(rows),
                "first": rows[0],
                "last": rows[-1],
                "note": "표 전체가 필요하면 덱으로 받아라",
            }
        blocks[name] = one
    out = _card_summary(card)
    out["material"] = card.get("material_name")
    out["material_id"] = card.get("material_id")
    out["blocks_detail"] = blocks
    out["source"] = {
        "test_run_ids": (card.get("source") or {}).get("test_run_ids"),
        "notes": (card.get("source") or {}).get("notes"),
        # 근거 시험의 처리 경고 · 시편마다 다른 속도(2026-11-14 에 생긴 칸) — 안내서는 「여기에
        # 실린다」 고 말하는데 어느 도구도 안 읽었다(2026-11-15 전반 점검).
        "warnings": (card.get("source") or {}).get("warnings") or [],
    }
    remarks = card.get("remarks") or []
    if remarks:
        out["remarks"] = [
            {
                "kind": one.get("kind"),
                "message": one.get("message"),
                "comment": one.get("comment"),
                "by": one.get("created_by_name"),
                # 「AI(MCP)」 면 그 사람 이름으로 AI 가 남긴 것이다 — 사람의 검토 의견으로 전하지 마라.
                "via": one.get("via"),
                "at": one.get("created_at"),
            }
            for one in remarks
        ]
    return out

# ── 덱 (3단계) ────────────────────────────────────────────────────────────────


@mcp.tool()
async def match_bom(ctx: Context, text: str) -> dict[str, Any]:
    """부품표(BOM)를 붙여넣어 **문헌 재료 후보**를 찾는다.

    한 줄이 `101, SUS304` 또는 `SUS304` 다(앞 숫자는 솔버의 재료 번호 MID).
    돌려주는 것은 **후보**지 확정이 아니다 — 어느 것을 쓸지는 사람이 정하고,
    그 결정을 `build_deck` 에 넘긴다.

    사내 재료(실측 카드)를 쓰려면 `search_materials` 로 찾아 그 카드 id 를
    `build_deck` 에 넘긴다 — **실측이 있으면 실측이 먼저다.**
    """
    got = await _send(ctx, "POST", "/catalog/deck/match", {"text": text})
    if "error" in got:
        return got
    return {
        "rows": [
            {
                "query": one.get("query"),
                "mid": one.get("mid"),
                "candidates": [
                    {
                        "catalog_material_id": c.get("id"),
                        "name": c.get("name"),
                        "value_count": c.get("value_count"),
                        "score": c.get("score"),
                    }
                    for c in one.get("candidates", [])
                ],
            }
            for one in got
        ],
        "hint": (
            "score 3=정확 일치 · 2=앞부분 · 1=포함. 후보가 없으면 이름이 다른 것이니"
            " 사람에게 확인한다 — 비슷한 이름을 임의로 고르지 않는다."
        ),
    }


#: 한 번에 나를 덱 줄 수. **넘으면 자르고 몇 줄이 남았는지 말한다** — 조용히
#: 잘라 주면 받는 사람이 온전한 파일인 줄 알고 저장한다.
MAX_DECK_LINES = 500


#: 받는 쪽 덱에서 재료 카드만 뽑아 보낼 때의 상한(글자) — 백엔드의 `base_deck` 상한과 같다.
BASE_DECK_MAX = 5_000_000


def _served_locally() -> bool:
    """이 MCP 서버가 **이 PC 에만** 열려 있나 — stdio 이거나 127.0.0.1 · localhost."""
    if os.environ.get("MATNEXUS_MCP_TRANSPORT", "streamable-http") == "stdio":
        return True
    return os.environ.get("MATNEXUS_MCP_HOST", "127.0.0.1") in ("127.0.0.1", "localhost")


def _file_arg(path: str, *, what: str) -> Path | dict[str, Any]:
    """도구의 **파일 경로 인자**를 읽어도 되나 — 되면 그 파일, 안 되면 `{"error": …}`(2026-11-28).

    경로는 MCP 서버가 도는 기계의 것이다. 같은 PC 의 클라이언트(Claude Code)면 사용자 PC 이지만,
    게이트웨이로 밖에 열면 **서버 디스크**다. 전에는 아무 경로나 열어 「파일이 없습니다 / 덱이 아닙니다」
    로 서버에 어떤 파일이 있는지 알려 줬고, UNC 경로면 서비스 계정이 밖으로 SMB 접속을 했다.

        UNC(`\\\\host\\share`)          늘 거절
        MATNEXUS_MCP_FILE_DIRS 를 적었다  그 폴더(세미콜론으로 여럿) 안의 파일만
        안 적었다                        이 PC 에만 연 서버에서만 — 밖에 열었으면 거절
    """
    raw = path.strip()
    if raw.startswith(("\\\\", "//")):
        return {"error": f"네트워크 경로(UNC)는 읽지 않습니다: {path}"}
    file = Path(raw).expanduser().resolve()
    roots = [
        Path(one.strip()).expanduser().resolve()
        for one in os.environ.get("MATNEXUS_MCP_FILE_DIRS", "").split(";")
        if one.strip()
    ]
    if roots:
        if not any(file.is_relative_to(root) for root in roots):
            return {
                "error": f"{what}은 허용 폴더(MATNEXUS_MCP_FILE_DIRS) 안의 파일만 읽습니다: {path}"
            }
    elif not _served_locally():
        return {
            "error": f"이 MCP 서버는 밖에 열려 있어 {what} 경로를 받지 않습니다 — 글자로 넘기거나, "
            "서버의 MATNEXUS_MCP_FILE_DIRS 에 읽어도 되는 폴더를 적으세요."
        }
    if not file.is_file():
        return {"error": f"{what}이 없습니다: {path}"}
    return file


def _material_cards(path: str) -> str | dict[str, Any]:
    """받는 쪽 LS-DYNA 덱 파일에서 **재료 카드(`*MAT…`)만** 뽑는다 — 차 한 대 덱은 수백 MB 다.

    칸을 읽지는 않는다(그것은 백엔드 `dyna_base` 하나다). `*KEYWORD` 줄은 남긴다 — `LONG=Y` 면 칸
    폭이 다르다.
    """
    file = _file_arg(path, what="덱 파일")
    if isinstance(file, dict):
        return file
    kept: list[str] = []
    inside = False
    size = 0
    try:
        with file.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.startswith("*"):
                    inside = line[1:4].upper() == "MAT"
                    if line[1:8].upper() == "KEYWORD":
                        kept.append(line)
                        continue
                if inside:
                    kept.append(line)
                    size += len(line)
                    if size > BASE_DECK_MAX:
                        return {"error": "덱의 재료 카드가 5백만 자를 넘습니다 — 재료 카드만 나눠 주세요."}
    except OSError as exc:
        return {"error": f"덱 파일을 읽지 못했습니다: {exc}"}
    if not kept:
        return {"error": f"재료 카드(*MAT…)가 없는 덱입니다: {path}"}
    return "".join(kept)


def _bom_row(one: dict[str, Any]) -> dict[str, Any]:
    """BOM 덱 줄 하나의 계보 — 빈 칸은 뺀다(줄이 수백 개면 대화가 그것으로 찬다)."""
    keys = (
        "mid",
        "name",
        "status",
        "format",
        "source",
        "card_code",
        "card_status",
        "material_code",
        "material_name",
        "test_run_codes",
        "catalog_material_id",
        "catalog_material_name",
        "curve_origin",
        "fallback",
        "kept",
    )
    return {key: one[key] for key in keys if one.get(key) not in (None, [], {})}


#: 덱 안내를 대화에 싣는 상한 — 줄이 수백 개면 안내만으로 대화가 찬다.
DECK_NOTES_MAX = 20


def _deck_notes(notes: list[str]) -> dict[str, Any]:
    """덱 안내 — **받은 덱 값에 관한 것은 자르지 않는다**(2026-11-28 전반 점검).

    「받은 덱에 없는 MID 라 MatNexus 의 값으로 냈다」 는 백엔드가 맨 끝에 붙여, 앞에서 20개로
    자르면 그것부터 사라졌다(ADR 0093 「없는 MID 는 알린다」). 그 밖의 안내는 상한까지 싣고
    뺀 수를 말한다."""
    deck = [one for one in notes if "받은 덱" in one]
    rest = [one for one in notes if "받은 덱" not in one]
    room = max(DECK_NOTES_MAX - len(deck), 0)
    shown = rest[:room] + deck
    dropped = len(notes) - len(shown)
    return {"notes": shown, **({"notes_dropped": dropped} if dropped else {})}


def _deck_body(text: str, include_text: bool) -> dict[str, Any]:
    """덱 본문을 실을지 정한다.

    처음에는 본문을 아예 안 냈다 — 「파일이 필요하면 화면에서 받아라」. 그런데
    그러면 **AI 로 끝까지 가는 길이 여기서 끊긴다**(실측 2026-09-10): 단위계를
    맞춘 덱을 서버가 만들어 놓고 본문을 안 주니, AI 가 SI 덱을 받아 손으로
    환산해 채워 넣었다. 고정폭 필드에 손대는 일이라 한 칸만 어긋나도 솔버가
    다른 값을 조용히 읽는다.

    그래서 **달라고 하면 준다.** 다만 상한을 둔다 — 대화가 덱으로 차면 그다음
    판단을 할 자리가 없어진다.
    """
    if not include_text:
        return {
            "note": (
                "본문은 안 실었다. 필요하면 `include_text=True` 로 다시 부르거나"
                " 화면(카드 → BOM 혼합 덱)에서 받는다."
            )
        }
    lines = text.splitlines()
    if len(lines) <= MAX_DECK_LINES:
        return {"deck": text}
    return {
        "deck": "\n".join(lines[:MAX_DECK_LINES]),
        "truncated": len(lines) - MAX_DECK_LINES,
        "note": (
            f"**잘렸다.** {len(lines)}줄 중 {MAX_DECK_LINES}줄만 실었다 — 이대로"
            " 저장하면 안 되는 파일이다. 온전한 파일은 화면(카드 → BOM 혼합 덱)"
            "에서 받는다."
        ),
    }


@mcp.tool()
async def property_coverage(ctx: Context, material_id: str) -> dict[str, Any]:
    """이 재료에 **어떤 물성이 어떤 조건에 어떤 등급으로** 있나 — 한 장(2026-09-16).

    `find_by_property` 의 반대 방향이다. 시험으로 잰 값(`measured`) · 사람이 적은 선언
    (`internal`) · 이어진 문헌 재료의 값(`catalog`)이 **물성 키 하나 아래** 같은 줄 모양으로
    선다. 처리에서 사람이 숫자로 넣은 탄성계수는 `entered`(등급 4, 잰 값 아님 — `counts.measured`
    에 안 센다):

        properties[].key / name / si_unit
        properties[].entries[]   origin · tier(1 좋음~4) · value_si · count · spread_si
                                 · conditions{temperature: K …} · method · ref_kind/ref_id
        counts                   samples · specimens · test_runs · adopted_results ·
                                 measured · internal · catalog
        unmapped                 공용어에 안 이어진 시험 스칼라·선언 항목 — **없는 게 아니라
                                 안 이어진 것**이다. 사람에게 「물성 매핑에서 이으면 보인다」

    **`series_id` 가 있는 줄은 문헌 곡선 · 산점 한 벌**이다 — `count` 가 점 수, `low_si~high_si`
    가 값 범위, `value_si` 는 가운데값, 점마다 갈리는 조건은 `condition_ranges`, 표준 조건이 아닌
    축(수명 · 변형률)은 `axis_label` · `axis_low~axis_high`. 점 하나하나가 필요하면
    `get_catalog_series(series_id)`.

    ## 「없다」 는 `counts` 가 답한다 — **다시 뒤지지 마라**

    `counts.measured` 가 0 이면 **잰 값은 없다**(채택된 처리 결과 · 묶음 결과 · DMA 온도별
    탄성률 표가 모두 여기로 센다). `specimens` 가 0 이면 시편부터 없는 것이다. 그 줄을
    보고도 `list_test_runs`·`get_statistics`·`get_material` 로
    한 번 더 확인하지 마라 — 같은 사실을 세 번 묻는 것이고, 답은 이미 여기 있다
    (기준선 4차에서 실제로 그렇게 다섯 번을 더 불렀다).

    ## 읽는 법

    「이 재료에 뭐가 있나」 에는 물성 이름을 죽 말하지 말고 **조건·등급과 함께** 말해라 —
    「항복강도: 23 °C 실측(등급 1, 표본 3) 305 MPa, 80 °C 문헌(등급 2) 500 MPa. 열물성은
    없음」. 값은 SI 다 — 사람에게는 `si_unit` 을 보고 관행 단위로 바꿔 말한다(Pa → MPa).
    빈 `properties` 는 「이 재료에 값이 하나도 없다」 다.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    return await _get(ctx, f"/materials/{resolved}/property-coverage")


@mcp.tool()
async def deck_readiness(ctx: Context, material_id: str) -> dict[str, Any]:
    """이 재료로 **어느 솔버 형식이 나오나 · 안 나오면 무엇이 없나 · 어디서 채우나** — 한 번에.

    덱을 시도하기 **전에** 본다. 전에는 카드를 열어 `available_formats` 를 봐야 「나오나」 를
    알았고, 「왜 안 나오나」 는 렌더 실패 메시지로만 알았다.

        formats[].ready            이 형식이 나온다 (확정 카드 먼저 대어 봄)
        formats[].card_id          나오면 그 카드 — 그대로 build_deck / render_card_deck 에
        formats[].missing[]        안 나오면 빠진 블록마다:
            .what                    무엇이 없나 (「소성 표」 「탄성 · 푸아송비」 …)
            .tests[]                 그 블록을 내는 시험 종류 — test_type_ids 가 비면 그 시험을
                                     만든 부서가 아직 없다
            .catalog                 이어진 문헌 재료에서 채택할 수 있는 값의 수 (adopt_catalog_values)
            .declarable_values       사람이 적어 넣을 수 있는 값 (create_declared_card)

    ## 사람에게 말하는 법

    「MAT_024 는 나옵니다(카드 「대표 TD」). Abaqus 점탄성은 Prony 표가 없어 안 나옵니다 —
    DMA 를 하면 생기고(등록된 시험 종류: 동적 점탄성), 문헌에는 채택할 값이 0건입니다.」
    처럼 **형식 · 빠진 것 · 채울 길**을 한 문장씩. 판정 규칙은 렌더와 같다 — 준비도가
    「나온다」 인데 덱이 안 나오면 그것은 버그다.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    return await _get(ctx, f"/fitting/materials/{resolved}/deck-readiness")


@mcp.tool()
async def build_deck(
    ctx: Context,
    rows: list[dict[str, Any]],
    units: str = DEFAULT_DECK_UNITS,
    format: str | None = None,
    include_text: bool = False,
    synthesize_missing_curves: bool = False,
    lit_format: str | None = None,
    on_missing_yield: str = "elastic",
    keep_deck_values: bool = False,
    base_deck: str | None = None,
    base_deck_path: str | None = None,
) -> dict[str, Any]:
    """재료 목록 → **해석용 덱 한 파일**. 재료 · 그 모델 안의 번호(MID) · 솔버만 있으면 된다.

    `rows` 는 재료마다 하나씩. **재료 id 만 주면 서버가 카드를 고른다**(확정된 것
    먼저, 그 형식으로 나오는 것):

        {"mid": 1, "name": "도어 이너", "material_id": "<사내 재료 id>"}
        {"mid": 2, "name": "필러", "card_id": "<특정 카드 id>"}          # 카드를 정해 줄 때
        {"mid": 3, "name": "힌지", "catalog_material_id": "<문헌 재료 id>"}

    ## `format` — 솔버를 고른다

    `get_card` 의 `available_formats` 나 `GET /fitting/formats` 의 key 다 — `abaqus` ·
    `openradioss` · `dyna` · `dyna_viscoelastic` …. **한 파일은 한 솔버다.** 비우면
    LS-DYNA 안에서 카드마다 가장 곡선다운 형식을 고른다. 줄 하나만 다른 형식으로
    내려면 그 줄에 `"format"` 을 준다 — 같은 솔버 안에서만 된다(다른 솔버면 그 줄은
    `skipped` 에 이유와 함께). 문헌 재료(`catalog_material_id`)도 **이 파일의 솔버로**
    실린다 — 그 솔버의 선형 형식(탄성·밀도·열물성)으로, 어느 형식이었는지는
    `literature_format` 에 온다. 다른 형식으로 내려면 `lit_format`(같은 솔버의 문헌 형식 key —
    틀리면 서버가 있는 것을 알려 준다).

    `mid` 는 **요청 쪽 모델의 번호 그대로** 덱에 박힌다(1~9,999,999, 파일 안에서
    유일). 돌아온 `format_family` 가 이 파일의 솔버다.

    ## 소성 없이 나간 줄 — `fallbacks` 를 반드시 사람에게 전해라

    소성 표가 없으면 탄성 형식(*MAT_ELASTIC)으로 나가고 `fallbacks` 에 적힌다(항복 없이 인장강도로
    지은 표도). 탄성 재료를 받지 않으려면 `on_missing_yield="reject"` — 그 줄은 `skipped` 로 간다.
    `rows` 가 줄마다 고른 카드 · 재료 · 근거 시험(계보)이다. 받는 쪽 덱의 ro · e · pr 을 지키려면
    `keep_deck_values=True` 와 그 덱(`base_deck` 글자 · `base_deck_path` 파일, LS-DYNA).

    `units` 는 `list_unit_systems()` 의 key 다. **기본은 `mm_n_tonne`(판재 CAE 의
    관행)이고 SI 가 아니다** — 받는 쪽 해석 모델의 계를 사용자에게 확인하고 넘겨라.
    어느 계로 뽑았는지는 덱 머리에도 적히지만 사람에게 말로도 전한다.

    `synthesize_missing_curves=True` 면 문헌 스칼라로 **곡선을 지어** 그 솔버의 소성
    덱까지 낸다 — 지어낸 곡선은 덱 각주에 「합성 — 실측이 아니다」 로 남고, 사람에게도
    그렇게 전해야 한다. 기본은 꺼져 있다.

    **문헌에 응력-변형률 곡선이 있으면 합성 대신 그 곡선을 쓴다**(고무는 그 곡선에 맞춘
    초탄성). 그런 줄은 `synthetic_count` 가 아니라 `measured_curve_count` 로 온다 — 잰 곡선을
    「합성」 이라고 전하지 마라.

    파일로 건네려면 `include_text=True` — 500줄이 넘으면 잘리고, **잘린 것은 저장하면 안 되는
    파일이다.** 본문을 손으로 고치지 마라(안내 `cards`).
    """
    payload: dict[str, Any] = {
        "rows": [
            {
                "mid": one.get("mid"),
                "name": one.get("name") or "",
                "card_id": one.get("card_id"),
                "material_id": one.get("material_id"),
                "catalog_material_id": one.get("catalog_material_id"),
                "format": one.get("format"),
                "synthesize": bool(
                    synthesize_missing_curves
                    and not one.get("card_id")
                    and not one.get("material_id")
                ),
            }
            for one in rows
        ],
        "units": units,
        "on_missing_yield": on_missing_yield,
    }
    if format:
        payload["format"] = format
    if lit_format:
        payload["lit_format"] = lit_format
    if keep_deck_values:
        payload["keep_deck_values"] = True
        if base_deck_path:
            cards = _material_cards(base_deck_path)
            if isinstance(cards, dict):
                return cards
            payload["base_deck"] = cards
        elif base_deck:
            payload["base_deck"] = base_deck
    got = await _send(ctx, "POST", "/fitting/decks/bom", payload)
    if "error" in got:
        return got
    text = got.get("text", "")
    fallbacks = got.get("fallbacks") or []
    return {
        "filename": got.get("filename"),
        "format_family": got.get("format_family"),
        "line_count": len(text.splitlines()),
        "card_count": got.get("card_count"),
        "literature_count": got.get("literature_count"),
        "literature_format": got.get("literature_format"),
        "synthetic_count": got.get("synthetic_count", 0),
        "measured_curve_count": got.get("measured_curve_count", 0),
        "skipped": got.get("skipped", []),
        # **탄성으로 대체한 줄**(2026-11-17, HWAX 연결) — 전에는 말없이 *MAT_ELASTIC 으로 나갔다.
        "fallbacks": fallbacks,
        **(
            {
                "fallback_note": f"{len(fallbacks)}개 줄이 소성 없이 나갔다 — 사람에게 그대로 "
                "전해라. 받지 않으려면 on_missing_yield='reject'."
            }
            if fallbacks
            else {}
        ),
        # 줄마다 무엇으로 나갔고 어디서 왔나 — 덱 MID 에서 카드 · 재료 · 시험으로(계보).
        "rows": [_bom_row(one) for one in got.get("rows") or []],
        # 백엔드의 안내(네킹 · 합성 · 받은 덱 값 · 온도 표) — 전에는 버렸다.
        **_deck_notes(got.get("notes") or []),
        # **기본은 머리(출처 각주)만이다.** 수백 줄이면 대화가 그것으로 찬다.
        "header": "\n".join(
            line for line in text.splitlines()[:40] if line.startswith(("$", "*", "#", "/"))
        ),
        **_deck_body(text, include_text),
        **(
            {"caveat": f"합성 곡선 {got.get('synthetic_count')}건이 실렸다 — 실측이 아니다"}
            if got.get("synthetic_count")
            else {}
        ),
    }


# ── 쓰기 ──────────────────────────────────────────────────────────────────────
#
# **삭제는 도구를 안 낸다.** 확정 · 채택 · 의뢰 제출 · 시험 파일 올리기 · 기준정보 새 값 ·
# 시험 종류 저장 · 해석용 정의 켜고 끄기는 2026-10-14 부터 낸다(ADR 0061) — 전부
# 미리보기가 기본이고, 미리보기를 사람에게 보이고 「그대로」 를 들은 뒤에 실행한다.


def _link_change(current: Any, catalog_material_id: str) -> dict[str, Any]:
    """이으면 **지금 연결이 어떻게 되나** — `replaces`(갈아 끼울 연결 · 없으면 null) · `already_linked`.

    `PUT /catalog/links/{id}` 는 재료당 하나라 다시 걸면 교체다(백엔드 `put_link`). 미리보기가 그것을
    안 보여, 이미 다른 문헌 재료에 이어진 재료가 말없이 바뀔 수 있었다(2026-11-15 전반 점검). 지금
    연결을 못 읽었으면 「없음」 으로 단정하지 않는다(`replaces_unknown`).
    """
    if not isinstance(current, dict) or "error" in current:
        reason = current.get("error") if isinstance(current, dict) else None
        return {
            "replaces_unknown": "지금 연결을 읽지 못했다"
            + (f"({reason})" if reason else "")
            + " — 다른 문헌 재료에 이어져 있으면 갈아 끼운다."
        }
    linked = current.get("catalog_material_id")
    if not linked:
        return {"replaces": None}
    if str(linked) == str(catalog_material_id).strip():
        return {"replaces": None, "already_linked": True}
    return {
        "replaces": {
            "catalog_material_id": linked,
            "name": current.get("name"),
            "value_count": current.get("value_count"),
        }
    }


@mcp.tool()
async def link_catalog_material(
    ctx: Context,
    material_id: str,
    catalog_material_id: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """사내 재료를 **문헌 재료에 잇는다** — BOM 덱 · 문헌 값 받아오기의 입구.

    `catalog_material_id` 를 비우면 지금 연결과 **서버의 연결 후보**만 준다 — 등급 · 별칭이
    문헌 재료의 코드 · 이름과 같거나(`code` · `name`) 이름이 그것으로 시작하는 것(`prefix`).
    `prefix` 는 열처리 · 충전재가 다를 수 있으니 어느 것인지 사람에게 묻는다. 후보에 없는
    문헌 재료면 같은 재료인 근거를 설명하고 확인받는다. 재료당 하나라 다시 이으면 갈아 끼운다(`replaces`).
    """
    # 후보만 보는 길은 읽기다 — 잇는 길만 쓰기로 해소한다(정확히 같지 않으면 되묻는다).
    resolved = await _resolve_material(ctx, material_id, write=catalog_material_id is not None)
    if isinstance(resolved, dict):
        return resolved
    material_id = resolved
    found = await _get(ctx, f"/catalog/links/{material_id}/candidates")
    if isinstance(found, dict) and "error" in found:
        return found
    candidates = found if isinstance(found, list) else []
    current = await _get(ctx, f"/catalog/links/{material_id}")
    if catalog_material_id is None:
        return {"material_id": material_id, "linked": current, "candidates": candidates}
    suggested = next(
        (one for one in candidates if str(one.get("catalog_material_id")) == catalog_material_id),
        None,
    )
    change = _link_change(current, catalog_material_id)
    if dry_run:
        if change.get("already_linked"):
            note = "이미 이 문헌 재료에 이어져 있다 — 실행해도 바뀌는 것이 없다."
        else:
            note = (
                "서버의 연결 후보에 있다."
                if suggested
                else "서버의 연결 후보에 **없다** — 같은 재료인 근거를 사용자에게 설명하고 "
                "확인받은 뒤 dry_run=False 로 부르세요."
            )
            if change.get("replaces"):
                note += (
                    " **지금 연결(`replaces`)을 갈아 끼운다** — 무엇이 무엇으로 바뀌는지 사람에게 "
                    "말하고 확인받는다. 이미 받아 온 문헌 값(선언 물성)은 그대로 남는다."
                )
            elif "replaces_unknown" in change:
                note += " " + change["replaces_unknown"]
        return {
            "dry_run": True,
            "will_link": {
                "material_id": material_id,
                "catalog_material_id": catalog_material_id,
                **({"name": suggested.get("name")} if suggested else {}),
            },
            **change,
            "server_suggested": suggested is not None,
            "matched_by": suggested.get("matched_by") if suggested else None,
            "note": note,
        }
    done = await _send(
        ctx, "PUT", f"/catalog/links/{material_id}", {"catalog_material_id": catalog_material_id}
    )
    # 무엇을 갈아 끼웠는지 실행 답에도 남긴다 — 되돌리려면 그 id 로 다시 잇는다.
    if isinstance(done, dict) and "error" not in done and change.get("replaces"):
        done = {**done, "replaced": change["replaces"]}
    return done


@mcp.tool()
async def adopt_catalog_values(
    ctx: Context,
    material_id: str,
    catalog_material_id: str,
    property_keys: list[str],
    dry_run: bool = True,
) -> dict[str, Any]:
    """문헌 값을 **사내 재료의 선언 물성으로 담는다**(스냅샷).

    담은 값은 복사본이라 카탈로그를 다시 이관해도 조용히 안 바뀐다. 출처는 참고문헌
    문자열로, 등급은 **그 문헌 값의 등급**으로 따라간다(서버가 숫자를 대 본다).

    **기본이 미리보기(dry_run=True)다** — 무엇이 담길지 먼저 보이고, 사람이
    확인한 뒤에 `dry_run=False` 로 다시 부른다. 이미 있는 항목은 **덮어쓴다**.

    `property_keys` 는 `get_catalog_material` 의 `property_key` 들이다.
    tier 4(추정) 값도 담을 수 있지만, 담기 전에 그 사실을 사람에게 말한다.
    """
    detail = await _get(ctx, f"/catalog/materials/{catalog_material_id}")
    if "error" in detail:
        return detail
    material = await _get(ctx, f"/materials/{material_id}")
    if "error" in material:
        return material

    wanted = set(property_keys)
    picked = [
        row
        for row in detail.get("values", [])
        if row.get("property_key") in wanted
        and row.get("representative")
        and row.get("value_num") is not None
    ]
    if not picked:
        return {
            "error": (
                "담을 값이 없습니다 — property_key 가 맞는지, 그 물성에 수치 대표값이"
                " 있는지 get_catalog_material 로 확인하세요."
            )
        }

    # **어디에 담을 수 있는지는 서버의 물성 매핑이 정한다.** 기준정보에서 항목을
    # 이으면 그 자리에서 여기 목록이 바뀐다 — 표를 여기 박아 두면 이어도 아무 일이
    # 없었다(2026-09-12). 같은 키에 눈금별로 여럿이면 첫 것을 쓴다.
    slots = await _get(ctx, "/catalog/properties/adoptable")
    if isinstance(slots, dict) and "error" in slots:
        return slots
    items: dict[str, tuple[str, str, str | None]] = {}
    for slot in slots:
        key = slot["property_key"]
        if key in items:
            continue
        if slot["place"] == "column":
            items[key] = ("column", slot["field"], None)
        elif slot.get("item"):
            items[key] = ("declared", slot["item"], slot.get("scale"))
    kinds = {"journal": "literature", "book": "literature", "database": "literature",
             "web": "literature", "other": "literature", "standard": "standard",
             "datasheet": "datasheet"}

    # 항목마다 값이 무엇에 따라 변하나 — 유전율이면 점에 주파수를 싣는다(온도를 실으면 거절).
    listed = await _get(ctx, "/materials/property-items")
    axes = {
        one.get("item"): one.get("condition_key") or "temperature_k"
        for one in (listed if isinstance(listed, list) else [])
    }

    planned: list[dict[str, Any]] = []
    declared: list[dict[str, Any]] = []
    patch: dict[str, Any] = {}
    for row in picked:
        target = items.get(row["property_key"])
        if target is None:
            planned.append(
                {
                    "property_key": row["property_key"],
                    "skipped": "담을 자리가 없는 물성 — 「온톨로지 편집」 의 물성 매핑에서 사내 항목에 이으면 담긴다",
                }
            )
            continue
        place, name, scale = target
        source = row.get("source") or {}
        origin = "estimate" if row.get("quality_tier") == 4 else kinds.get(source.get("kind"), "literature")
        reference = " · ".join(
            part
            for part in (source.get("title"), str(source.get("year") or "") or None,
                         row.get("source_detail"))
            if part
        ) or "문헌 카탈로그"
        reference = f"{reference} [tier {row.get('quality_tier')}]"
        if place == "column":
            if name == "density":
                patch["density"], patch["density_unit"] = row["value_num"], "kg/m3"
            elif 0 <= row["value_num"] < 0.5:
                patch["poisson_ratio"] = row["value_num"]
            else:
                planned.append({"property": name, "skipped": "서버 제약 밖의 값(0 ≤ ν < 0.5)"})
                continue
            # **기본 칸에도 근거를 함께**(2026-11-14, VOC 50) — 숫자만 보내면 카드가 「재료
            # 공칭(등급 3)」 으로 봐 추정(4)이 올라가 보였다. 서버가 그 문헌 값과 대 보고 등급을 잇는다.
            patch[f"{name}_source"] = origin
            patch[f"{name}_reference"] = reference
            patch[f"{name}_catalog_value_ids"] = [row["id"]]
        else:
            point: dict[str, Any] = {
                "value": row["value_num"],
                "temperature_k": declared_points.catalog_condition(row.get("conditions"), "temperature_k"),
            }
            axis = axes.get(name, "temperature_k")
            if axis != "temperature_k":
                point[axis] = declared_points.catalog_condition(row.get("conditions"), axis)
            same = next((one for one in declared if one["item"] == name), None)
            if same is not None:
                # **한 항목은 한 줄이다** — 같은 물성의 값이 여럿이면(1 MHz · 1 GHz) 점으로 모은다.
                same["points"].append(point)
                same["catalog_value_ids"].append(row["id"])
                # 정의 단위가 SI 가 아니면 이 숫자는 SI 가 아니다 — 서버가 받아 올 때 SI 로 바꾼다.
                planned.append({"property": name, "value": row["value_num"], "added_to": name})
                continue
            declared.append(
                {
                    "item": name,
                    "points": [point],
                    # 눈금이 붙은 매핑(경도 HV)은 그 눈금으로 — 서버가 눈금 없는 경도를 거절한다.
                    **({"scale": scale} if scale else {}),
                    "source": origin,
                    "reference": reference,
                    "note": "문헌 물성 카탈로그에서 채택 (스냅샷)",
                    # **어느 문헌 값에서 왔는지** — 서버가 대 보고 그 등급을 잇는다(2026-10-03).
                    # 안 주면 출처로만 등급이 정해져 1등급 논문 값도 3 이 된다.
                    "catalog_value_ids": [row["id"]],
                }
            )
        planned.append(
            {
                "property": name,
                "value": row["value_num"],
                "unit": row.get("unit"),
                "quality_tier": row.get("quality_tier"),
                "source": reference,
                **({"caveat": "tier 4 — 추정·가정값이다"} if row.get("quality_tier") == 4 else {}),
            }
        )

    # **측정 온도가 값마다 다르면 비운다** — 주파수 · 파장 축 항목에서 온도까지 다르면 2차원
    # 표인데 서버는 그것을 안 받는다. 비운 사실은 메모에 남긴다(조용히 지우지 않는다).
    for one in declared:
        declared_points.drop_mixed_temperatures(one, axes.get(one["item"], "temperature_k"))

    if dry_run:
        stored = {row.get("item"): row for row in material.get("declared_properties") or []}
        warnings = {
            one["item"]: warning
            for one in declared
            if (warning := declared_points.approval_warning(stored.get(one["item"])))
        }
        return {
            "dry_run": True,
            "material": material.get("record_name"),
            "will_adopt": planned,
            **({"approval_warnings": warnings} if warnings else {}),
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 이미 있는 항목은 덮어씁니다.",
        }

    if declared:
        # **선언 물성은 통째 교체다** — 기존 줄을 되보내고 담는 것만 더한다.
        keep = {one["item"] for one in declared}
        merged = [
            {
                "item": row["item"],
                "points": declared_points.resent_points(row.get("points", [])),
                "input_unit": row.get("input_unit"),
                "scale": row.get("scale"),
                "source": row.get("source"),
                "reference": row.get("reference"),
                "note": row.get("note"),
                # **되보낼 때 빠뜨리면 θ₀ 가 지워지고 승인이 풀린다** — 통째 교체다.
                "secant_reference_k": row.get("secant_reference_k"),
            }
            for row in material.get("declared_properties", [])
            if row.get("item") not in keep
        ]
        patch["declared_properties"] = merged + declared

    done = await _send(ctx, "PATCH", f"/materials/{material_id}", patch)
    if "error" in done:
        return done
    return {
        "ok": True,
        "material": done.get("record_name"),
        "adopted": planned,
        "note": "담은 값은 스냅샷이다 — 카탈로그를 다시 이관해도 안 바뀐다.",
    }


def _curve_basis(
    kind: str | None, method: str | None, k: float | None
) -> dict[str, Any] | None:
    """대표 곡선 기준(ADR 0041) — 비우면 평균(서버 기본)."""
    if kind is None and method is None and k is None:
        return None
    return {"kind": kind or "mean", "method": method, "k": k}


@mcp.tool()
async def relocate_specimens(
    ctx: Context,
    specimen_ids: list[str],
    spec_thickness: float,
    spec_thickness_unit: str = "mm",
    card_actions: dict[str, str] | None = None,
    comment: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """두께가 다른 재료에 잘못 넣은 시편을 **같은 재료의 그 두께로 옮긴다**(ADR 0042).

    고른 시편만 간다 — 그 두께의 같은 재료가 있으면 합치고, 없으면 복사해 만든다. 시료가
    통째면 시료째, 일부면 같은 로트의 새 시료로. 이름은 시험까지 바뀐다(번호 S·P·T 는 그대로).

    **기본이 미리보기(dry_run=True)** — 무엇이 어디로 가는지와 **걸린 카드**를 돌려준다.
    걸린 카드에는 옮기면 코멘트가 반드시 붙는다. `card_actions` 로 카드마다 `note`(기본) ·
    `deprecate`(사용 중지)를 고르는데 **사람에게 물어 정하라** — 확정 카드를 내리는 일이다.

    시편 id 는 `list_specimens` 가 준다. 두께 범위로 잘못 든 것을 찾으려면 그 도구의
    거르기를 쓴다.
    """
    body: dict[str, Any] = {
        "specimen_ids": specimen_ids,
        "spec_thickness": spec_thickness,
        "spec_thickness_unit": spec_thickness_unit,
        "card_actions": card_actions or {},
        "comment": comment,
    }
    if dry_run:
        plan = await _send(ctx, "POST", "/specimens/relocate-plan", body)
        if isinstance(plan, dict) and "error" not in plan:
            plan = {
                "dry_run": True,
                **plan,
                "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 걸린 카드는 사람에게 보이세요.",
            }
        return plan
    return await _send(ctx, "POST", "/specimens/relocate", body)


@mcp.tool()
async def move_samples(
    ctx: Context,
    sample_ids: list[str],
    target_material_id: str,
    card_actions: dict[str, str] | None = None,
    comment: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """잘못 고른 재료에 넣은 시료를 **시료째 사람이 고른 재료로 옮긴다**(VOC 59, v1.316.0).

    `relocate_specimens` 는 두께로 받을 재료를 계산하고, 이것은 받을 재료를 직접 받는다. 받을 재료는
    분류(Family · Category · Grade)가 같아야 하고, 받는 재료 · 시료 · 시편을 고칠 수 있어야 한다 —
    서버가 판정하고 막힌 까닭(`blocked`)을 준다. 시료를 쪼개지 않는다(의뢰 연결). 번호 S·P·T ·
    처리 결과 · 채택은 따라가고 이름은 받은 재료 기준으로 바뀐다.

    **기본이 미리보기(dry_run=True)** — 걸린 카드에는 코멘트가 반드시 붙는다. `card_actions`
    (`note` · `deprecate`)는 **사람에게 물어 정하라.**
    """
    body: dict[str, Any] = {
        "sample_ids": sample_ids,
        "target_material_id": target_material_id,
        "card_actions": card_actions or {},
        "comment": comment,
    }
    if dry_run:
        plan = await _send(ctx, "POST", "/samples/move-plan", body)
        if isinstance(plan, dict) and "error" not in plan:
            plan = {
                "dry_run": True,
                **plan,
                "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 걸린 카드는 사람에게 보이세요.",
            }
        return plan
    return await _send(ctx, "POST", "/samples/move", body)


@mcp.tool()
async def merge_materials(
    ctx: Context,
    material_id: str,
    target_material_id: str,
    comment: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """두 번 등록한 재료를 하나로 — 시료 · 카드 · 기록을 받는 재료로, 빈 칸만 채운다(다르면 받는
    재료 우선 `kept`). 옛 재료는 휴지통. **기본 미리보기** — `kept` · `left` 를 사람에게 보인 뒤."""
    body: dict[str, Any] = {"target_material_id": target_material_id, "comment": comment}
    if dry_run:
        plan = await _send(ctx, "POST", f"/materials/{material_id}/merge-plan", body)
        if isinstance(plan, dict) and "error" not in plan:
            plan = {
                "dry_run": True,
                **plan,
                "note": "값이 달라 받는 재료의 것을 두는 칸(kept)과 옛 재료에 남는 것(left)을 "
                "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
            }
        return plan
    return await _send(ctx, "POST", f"/materials/{material_id}/merge", body)


@mcp.tool()
async def preview_card_fit(
    ctx: Context,
    material_id: str,
    test_type: str,
    orientation: str,
    test_run_ids: list[str] | None = None,
    families: list[str] | None = None,
    extrapolate_to: float | None = None,
    basis: str | None = None,
    basis_method: str | None = None,
    basis_k: float | None = None,
    blend_primary: str | None = None,
    blend_with: str | None = None,
    blend_weight: float | None = None,
    temperature_k: float | str | None = None,
) -> dict[str, Any]:
    """시험 곡선에 **여러 경화식을 맞춰 견준다** — 저장하지 않는다.

    카드를 만들기 전에 여기부터 온다. 대표 곡선을 뽑고 등록된 식들을 각각 맞춰
    상대 RMSE 와 적합 구간을 돌려준다.

    ## **RMSE 로 고르지 마라**

    이 도구는 순서를 매겨 주지만 **어느 것이 맞는지 고르지 않는다.** 적합 구간에서
    거의 같은 두 식이 그 밖에서 크게 갈리기 때문이다 — Swift 는 과대, Voce 는 과소
    예측하는 경향이 알려져 있고, 어디까지 쓸 것인지는 해석하는 사람이 안다.
    후보를 사람에게 보이고 **골라 달라고 해라.**

    `extrapolate_to` 로 그 구간 밖까지 늘려 그려 볼 수 있다 — 두 식이 얼마나
    갈리는지 숫자로 보여 줄 수 있다.

    `blend_primary` · `blend_with` · `blend_weight`(0~1, primary 쪽 비중) 셋을 함께 주면
    두 식을 섞은 곡선이 `fits` 에 하나 더 선다 — `create_card_from_tests` 의 혼합을 미리 본다.
    비중은 데이터가 못 정한다 — 사람에게 물어라.

    `test_run_ids` 를 주면 **그 시험들만** 쓴다(이상치 하나를 빼고 다시 보는 것이
    실무의 정상 작업이다). 비우면 채택된 것 전부.

    `basis` — 대표 곡선: `mean`(기본) · `median` · `upper` · `lower`. 상·하한은 `basis_method`
    (`sd` 는 `basis_k` 필수 · `tolerance` · `envelope` · `specimen`)를 함께. **어느 것을 쓸지는
    해석 목적이 정한다(강도 평가는 하한 …) — 고르지 말고 사람에게 물어라.**
    """
    body: dict[str, Any] = {
        "material_id": material_id,
        "test_type_key": test_type,
        "orientation": orientation,
        "test_run_ids": test_run_ids,
        "families": families or [],
        "extrapolate_to": extrapolate_to,
        "basis": _curve_basis(basis, basis_method, basis_k),
        **_temperature_field(temperature_k),
    }
    # 혼합은 **준 것만** 싣는다 — 안 주면 전과 같은 본문이다.
    for name, value in (
        ("blend_primary", blend_primary),
        ("blend_with", blend_with),
        ("blend_weight", blend_weight),
    ):
        if value is not None:
            body[name] = value
    answer = await _send(ctx, "POST", "/fitting/preview", body)
    if not isinstance(answer, dict):
        return {"error": "적합 응답을 읽지 못했습니다."}
    if "error" in answer:
        return answer

    # **곡선 점을 통째로 내지 않는다.** 식마다 수백 점이라 대화가 그것으로 찬다 —
    # 고르는 데 필요한 것은 오차와 구간이다.
    fits = [
        {
            "family": one.get("family"),
            "label": one.get("label"),
            "relative_rmse": one.get("relative_rmse"),
            "r_squared": one.get("r_squared"),
            "max_residual": one.get("max_residual"),
            "fitted_range": [one.get("strain_min"), one.get("strain_max")],
            "parameters": [
                {
                    "name": two.get("name"),
                    "value": two.get("value"),
                    "unit": two.get("si_unit"),
                }
                for two in one.get("parameters") or []
            ],
            "notes": one.get("notes") or [],
        }
        for one in answer.get("fits") or []
    ]
    return {
        "sample_count": answer.get("sample_count"),
        "basis": answer.get("basis_label"),
        "point_count": len(answer.get("source_points") or []),
        "fits": fits,
        "inherited": answer.get("elastic") or [],
        "notes": answer.get("notes") or [],
        # 대표를 만든 시험들의 경고와 구간이 짧은 시편 — 저장하면 카드 근거에 그대로 남는 것이라
        # 고르기 전에 보여야 한다(2026-11-15 전반 점검: 전에는 버렸다).
        "warnings": _source_warnings({"source": {"warnings": answer.get("warnings") or []}}),
        "short_runs": answer.get("short_runs") or [],
        "hint": (
            "**RMSE 가 가장 낮은 것을 자동으로 고르지 마라.** 적합 구간 밖에서 식들이"
            " 갈린다 — 후보를 사람에게 보이고 어디까지 쓸 것인지 물어라."
        ),
    }


@mcp.tool()
async def list_groups(ctx: Context, material_id: str) -> dict[str, Any]:
    """재료의 **묶음 결과** — 반복 시편·속도별·온도별·Prony 를 하나로 묶은 것(2026-09-20).
    없으면 `create_group` 으로 만든다.

    카드의 세 갈래(속도 의존·점탄성·확장 묶음)가 이것을 받는다. `plugin_id` 가 어느
    갈래인지 말한다:

        tensile.rate_family         속도별 → `create_card_from_group` (속도 의존 소성)
        viscoelastic.prony_group    Prony 여럿 → `create_card_from_group` (점탄성)
        그 밖(확장이 card= 로 선언) → `create_card_from_group` (공용 길)

    `used` 가 **실제로 쓴 시험**이다 — 고른 것과 다를 수 있다(대표를 고르면 하나만 쓴다).
    `warnings` 는 그대로 사람에게 옮긴다.
    """
    resolved = await _resolve_material(ctx, material_id)
    if isinstance(resolved, dict):
        return resolved
    got = await _get(ctx, f"/groups/materials/{resolved}")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    out = {
        "material_id": resolved,
        "count": len(rows),
        "groups": [
            {
                "id": one.get("id"),
                "plugin_id": one.get("plugin_id"),
                "plugin_version": one.get("plugin_version"),
                "member_count": len(one.get("members") or []),
                "used_count": len(one.get("used") or []),
                "values_si": one.get("values"),
                "warnings": one.get("warnings"),
                "note": one.get("note"),
                "created_at": one.get("created_at"),
            }
            for one in rows
        ],
    }
    return _complete(out, whole=True)


def _group_kind(spec: dict[str, Any]) -> dict[str, Any]:
    """고를 수 있는 묶음 하나(`GET /groups/kinds`) — 구성원 조건과 옵션만 추린다."""
    wanted = ("name", "label", "type", "default", "choices", "help")
    return {
        "id": spec.get("id"),
        "label": spec.get("label"),
        "applies_to": spec.get("applies_to"),
        "needs": spec.get("needs"),
        **({"needs_by_type": spec["needs_by_type"]} if spec.get("needs_by_type") else {}),
        "min_members": spec.get("min_members"),
        "makes_card": spec.get("makes_card"),
        "params": [
            {key: one.get(key) for key in wanted if one.get(key) not in (None, [], "")}
            for one in spec.get("params") or []
        ],
    }


async def _group_member(ctx: Context, run_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    """미리보기의 구성원 한 줄 — **서버가 묶을 때 보는 조건**(종류 · 보류 · 채택 결과 · 대표
    마스터커브)을 미리 본다. 계산은 안 한다(겹친 구간 · 외삽은 만들 때 서버가 본다)."""
    run = await _get(ctx, f"/test-runs/{run_id}")
    if "error" in run:
        return {"test_run_id": run_id, "problem": run["error"]}
    kind = run.get("test_type_key")
    by_type = spec.get("needs_by_type") or {}
    accepted = set(by_type) if by_type else set(spec.get("applies_to") or [])
    need = by_type.get(kind, spec.get("needs")) if by_type else spec.get("needs")
    conditions = run.get("conditions") or {}
    problem = None
    if accepted and kind not in accepted:
        problem = f"이 묶음이 받지 않는 시험 종류입니다({kind}) — 받는 것: {', '.join(sorted(accepted))}"
    elif run.get("hold_reason"):
        problem = f"물성 사용 보류 — {run['hold_reason']}"
    elif need == "adopted_result" and not run.get("adopted_result_id"):
        problem = "채택된 처리 결과가 없습니다 — 처리하고 채택해야 묶입니다"
    elif need == "master_curve":
        curves = await _get(ctx, f"/viscoelastic/runs/{run_id}/master-curves")
        rows = curves if isinstance(curves, list) else []
        if not rows:
            problem = "마스터커브가 없습니다 — 먼저 겹쳐야 묶입니다(build_master_curve)"
        elif not any(one.get("is_primary") for one in rows):
            problem = "대표 마스터커브가 없습니다 — 사람이 그 시험의 대표를 골라야 묶입니다"
    temperature = conditions.get("temperature")
    return {
        "test_run_id": run_id,
        "name": run.get("record_name"),
        "test_type": kind,
        "needs": need,
        "material_id": run.get("material_id"),
        **({"temperature_k": temperature} if isinstance(temperature, int | float) else {}),
        **(
            {"deformation_mode": conditions["deformation_mode"]}
            if conditions.get("deformation_mode")
            else {}
        ),
        **({"problem": problem} if problem else {}),
    }


@mcp.tool()
async def create_group(
    ctx: Context,
    plugin_id: str,
    test_run_ids: list[str],
    options: dict[str, Any] | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """여러 시험을 **묶음**(글로벌 피팅)으로 — 속도별 · Prony 여럿 · 응력완화 + DMA 마스터커브 등.
    카드는 그 뒤 `create_card_from_group`.

    `plugin_id` 를 모르면 아무 값으로 부른다 — `kinds` 에 묶음마다 구성원 조건(`needs` · 시험
    종류별 `needs_by_type`)과 옵션(`params`)이 온다. 미리보기(기본)는 **계산하지 않고** 시험마다
    종류 · 채택 결과 · 대표 마스터커브 · 보류와 재료가 하나인지를 본다(`problems`). 계산의 거절
    (겹친 구간 · 외삽)은 만들 때 까닭과 함께 오고 아무것도 안 남는다. `options` 의 값(푸아송비
    등)은 지어 넣지 마라 — 비우면 서버가 재료에서 찾거나 거절한다. 안내 `cards`.
    """
    kinds = await _get(ctx, "/groups/kinds")
    if isinstance(kinds, dict) and "error" in kinds:
        return kinds
    specs = [one for one in kinds if isinstance(one, dict)] if isinstance(kinds, list) else []
    spec = next((one for one in specs if one.get("id") == plugin_id), None)
    if spec is None:
        return {
            "error": f"그런 묶음이 없습니다: {plugin_id} — `kinds` 에서 고르세요.",
            "kinds": [_group_kind(one) for one in specs],
        }
    if not test_run_ids or len(test_run_ids) > 50:
        return {"error": f"시험은 1~50건입니다 — {len(test_run_ids)}건을 받았습니다."}
    runs: list[str] = []
    for one in test_run_ids:
        resolved = await _resolve_run(ctx, one, write=True)
        if isinstance(resolved, dict):
            return resolved
        runs.append(resolved)
    runs = list(dict.fromkeys(runs))
    members = [await _group_member(ctx, run, spec) for run in runs]
    problems = [
        f"{one.get('name') or one['test_run_id']}: {one['problem']}"
        for one in members
        if one.get("problem")
    ]
    materials = {one.get("material_id") for one in members if one.get("material_id")}
    if len(materials) > 1:
        problems.append(f"재료가 {len(materials)}가지 섞여 있습니다 — 묶음은 한 재료 안에서만 만듭니다.")
    least = int(spec.get("min_members") or 2)
    if len(runs) < least:
        problems.append(f"시험이 {least}건 이상 필요합니다(지금 {len(runs)}건).")
    known = {str(one.get("name")) for one in spec.get("params") or []}
    unknown = sorted(set(options or {}) - known)
    if unknown:
        # 모르는 옵션은 서버가 계산 함수에 그대로 넘겨 500 이 된다 — 여기서 막는다.
        problems.append(
            f"이 묶음이 모르는 옵션입니다: {', '.join(unknown)} — 받는 것: "
            f"{', '.join(sorted(known)) or '없음'}."
        )
    cautions: list[str] = []
    by_type = spec.get("needs_by_type") or {}
    absent = [key for key in by_type if key not in {one.get("test_type") for one in members}]
    if by_type and absent:
        cautions.append(
            f"이 묶음은 {' · '.join(by_type)} 시험을 함께 받습니다 — 고른 것에 "
            f"{', '.join(absent)} 이(가) 없습니다."
        )
    body = {"plugin_id": plugin_id, "run_ids": runs, "options": dict(options or {}), "note": note}
    if dry_run:
        return {
            "dry_run": True,
            "plugin": _group_kind(spec),
            "members": members,
            "problems": problems,
            "cautions": cautions,
            "will_create": body,
            "note": (
                "막히는 것이 있어 만들 수 없습니다 — `problems` 를 사람에게 옮기세요."
                if problems
                else "미리보기는 계산하지 않습니다 — 계산이 막으면 만들 때 까닭과 함께 거절되고 "
                "아무것도 안 남습니다. 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
            ),
        }
    if problems:
        return {"error": "묶을 수 없습니다 — 미리보기의 problems 를 보세요.", "problems": problems}
    made = await _send(ctx, "POST", "/groups", body)
    if "error" in made:
        return made
    return {
        "id": made.get("id"),
        "plugin_id": made.get("plugin_id"),
        "plugin_version": made.get("plugin_version"),
        "member_count": len(made.get("members") or []),
        "used": made.get("used"),
        "values_si": made.get("values"),
        "warnings": made.get("warnings"),
        "next": (
            f'카드는 create_card_from_group(group_result_id="{made.get("id")}", '
            f'plugin_id="{plugin_id}", label=…) — 미리보기부터.'
            if spec.get("makes_card")
            else "이 묶음은 카드를 만들지 않습니다."
        ),
        "hint": "`warnings` 는 그대로 사람에게 옮겨라 — 막지는 않았지만 감수하고 묶은 것이다.",
    }


#: 묶음 플러그인 → 카드 경로. 속도·점탄성은 저마다 규칙이 있어 경로가 따로다.
_GROUP_CARD_PATHS = {
    "tensile.rate_family": "/fitting/cards/rate-dependent",
    "viscoelastic.prony_group": "/fitting/cards/viscoelastic",
}


@mcp.tool()
async def create_card_from_group(
    ctx: Context,
    group_result_id: str,
    label: str,
    plugin_id: str | None = None,
    poisson_ratio: float | None = None,
    density: float | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """묶음 결과에서 카드 초안 — 속도 의존·점탄성·확장 묶음을 **한 길로**(2026-09-20).

    `list_groups` 의 `plugin_id` 를 **그대로 넘겨라** — 그것으로 서버 경로를 고른다
    (속도·점탄성은 저마다 규칙이 있어 경로가 따로다). 비우면 공용 길로 가고, 그 묶음이
    공용 길을 안 받으면 서버가 거절한다. **기본이 미리보기(dry_run=True)** 이고, 만들어도
    **초안**이다 — 확정은 사람이.

        poisson_ratio · density   시험이 주지 않는 값. 비우면 재료에서 물려받고, 없으면
                                  서버가 거절한다 — **지어 넣지 마라**, 사람에게 물어라.
                                  density 는 **SI(kg/m³)** 다(화면의 tonne/mm³ 숫자가 아니다).

    전단(G′) DMA 를 이은 묶음이면 `poisson_ratio` 를 묶음이 쓴 ν(`dma_poisson_ratio`)와 같게.
    """
    body = {
        "group_result_id": group_result_id,
        "label": label,
        "poisson_ratio": poisson_ratio,
        "density": density,
        "note": note,
    }
    path = _GROUP_CARD_PATHS.get(str(plugin_id), "/fitting/cards/from-group")
    if dry_run:
        return {
            "dry_run": True,
            "will_create": body,
            "path": path,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 만들어도 초안입니다.",
        }
    return await _send(ctx, "POST", path, body)


@mcp.tool()
async def create_viscoelastic_card(
    ctx: Context,
    prony_fit_id: str,
    label: str,
    poisson_ratio: float | None = None,
    density: float | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Prony 적합 **하나**에서 점탄성 카드 초안 — 시편 하나의 마스터커브에서.

    여러 시편을 묶은 것이면 `create_card_from_group` 이다. `prony_fit_id` 는
    `get_prony_fits` 의 `fits[].id`. **DMA 는 푸아송비를 재지 않는다** — 재료에서 물려받고
    없으면 사람에게 묻는다. 기본이 미리보기이고 만들어도 초안이다.
    """
    body = {
        "prony_fit_id": prony_fit_id,
        "label": label,
        "poisson_ratio": poisson_ratio,
        "density": density,
        "note": note,
    }
    if dry_run:
        return {
            "dry_run": True,
            "will_create": body,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 만들어도 초안입니다.",
        }
    return await _send(ctx, "POST", "/fitting/cards/viscoelastic", body)


@mcp.tool()
async def create_lve_card(
    ctx: Context,
    material_id: str,
    test_type: str,
    orientation: str,
    label: str,
    poisson_ratio: float | None = None,
    density: float | None = None,
    include_declared: bool = False,
    note: str | None = None,
    dry_run: bool = True,
    temperature_k: float | str | None = None,
) -> dict[str, Any]:
    """DMA 변형률 스윕의 **선형 구간 탄성률** 카드 초안 — 통계 묶음(재료·종류·방향)에서.

    `get_statistics` 가 그 묶음에 선형 탄성률을 갖고 있어야 한다. `include_declared` 는
    재료에 적어 둔 열물성을 `thermal` 블록으로 함께 싣는다. 기본이 미리보기이고 만들어도
    초안이다.
    """
    resolved = await _resolve_material(ctx, material_id, write=True)
    if isinstance(resolved, dict):
        return resolved
    body = {
        "material_id": resolved,
        "test_type_key": test_type,
        "orientation": orientation,
        "label": label,
        "poisson_ratio": poisson_ratio,
        "density": density,
        "include_declared": include_declared,
        "note": note,
        **_temperature_field(temperature_k),
    }
    if dry_run:
        return {
            "dry_run": True,
            "will_create": body,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 만들어도 초안입니다.",
        }
    return await _send(ctx, "POST", "/fitting/cards/lve", body)


def _same_frequency(left: Any, right: float) -> bool:
    try:
        return abs(float(left) - right) <= 1e-9 * max(abs(right), 1.0)
    except (TypeError, ValueError):
        return False


@mcp.tool()
async def create_dma_temperature_card(
    ctx: Context,
    test_run_ids: list[str],
    label: str,
    frequency_hz: float = 1.0,
    poisson_ratio: float | None = None,
    note: str | None = None,
    dry_run: bool = True,
    average: str = "grid",
) -> dict[str, Any]:
    """DMA 의 **온도별 저장 탄성률(E′ · E″ · tan δ) 카드** 초안 — 시험마다 그 주파수의 표에서.

    시험이 여럿이면 **시편 평균**이다(줄마다 변동계수 · 시편 수) — `average`: grid(1 K 격자
    보간, 온도를 올리며 잰 시험) · union(잰 온도 모으기, 한 온도씩 잰 시험) · matched(모든
    시편에 ±0.5 K 로 있는 온도만 — 램프 시험은 0줄이 되기 쉽다). 같은 재료 ·
    시험 종류 · 방향이어야 한다. 표가 없는 시험은 넣을 때 그 주파수로 만든다 — 잰 범위 밖의 온도는
    외삽하지 않고 뺀다(미리보기의 `sweeps_outside` · `all_sweeps_reach_hz`). 정적 탄성계수와 뜻이 달라 탄성 블록에 안 싣는다. G′ 로 잰 표는
    `poisson_ratio`(비우면 재료 값)로 E 로 옮긴다. 기본이 미리보기이고 만들어도 초안이다 —
    표가 다 있으면 미리보기가 `average_preview`(줄 수 · 시편 수별 줄 · `cautions`)를 준다.
    """
    if len(test_run_ids) > 50:
        return {"error": f"시험은 50건까지입니다 — {len(test_run_ids)}건을 받았습니다."}
    runs: list[str] = []
    for one in test_run_ids[:50]:
        resolved = await _resolve_run(ctx, one, write=True)
        if isinstance(resolved, dict):
            return resolved
        runs.append(resolved)
    if not runs:
        return {"error": "시험을 하나 이상 주세요."}
    plan: list[dict[str, Any]] = []
    for run in runs:
        tables = await _get(ctx, f"/viscoelastic/runs/{run}/modulus-tables")
        if isinstance(tables, dict) and "error" in tables:
            return {**tables, "test_run_id": run}
        # 같은 주파수의 표가 여럿이면 가장 최근 것 — 표는 불변이라 새로 만든 쪽이 지금의 읽기다.
        same = [
            one
            for one in (tables if isinstance(tables, list) else [])
            if _same_frequency(one.get("frequency_hz"), frequency_hz)
        ]
        found = max(same, key=lambda one: str(one.get("created_at") or ""), default=None)
        temps = [row.get("temperature_k") for row in (found or {}).get("rows") or []]
        reach: dict[str, Any] = {}
        if found is None:
            # 아직 표가 없으면 **그 주파수가 잰 범위 안인지**를 미리 — 밖인 온도는 빠진다.
            sweeps = await _get(ctx, f"/viscoelastic/runs/{run}/sweeps")
            spans = [
                (one.get("minimum_frequency_hz"), one.get("maximum_frequency_hz"))
                for one in (sweeps.get("items") or [] if isinstance(sweeps, dict) else [])
                if one.get("minimum_frequency_hz") and one.get("maximum_frequency_hz")
            ]
            if spans:
                reach = {
                    "sweeps": len(spans),
                    "all_sweeps_reach_hz": [
                        max(low for low, _ in spans),
                        min(high for _, high in spans),
                    ],
                    "sweeps_outside": sum(
                        1 for low, high in spans if not low <= frequency_hz <= high
                    ),
                }
        plan.append(
            {
                "test_run_id": run,
                "modulus_table_id": (found or {}).get("id"),
                "will_build": found is None,
                **(
                    {
                        "rows": len(temps),
                        "temperature_k": [min(temps), max(temps)] if temps else None,
                        "modulus_basis": found.get("modulus_basis"),
                        "notes": found.get("notes") or [],
                    }
                    if found
                    else reach
                ),
            }
        )
    if average not in ("grid", "union", "matched"):
        return {"error": "average 는 grid · union · matched 중 하나입니다."}
    # **화면과 같은 기본값(grid)을 보낸다**(2026-11-14 검토) — 안 보내면 서버의 하위 호환
    # 기본값 matched 로 평균해, 온도를 올리며 잰 시험 셋이 0줄로 거절됐다.
    body: dict[str, Any] = {
        "label": label,
        "poisson_ratio": poisson_ratio,
        "note": note,
        "average": average,
    }
    if dry_run:
        building = sum(1 for one in plan if one["will_build"])
        # 모든 스윕의 범위 밖이면 표가 한 줄도 안 나온다 — 넣으면 거절된다(외삽하지 않는다).
        blocked = [
            one["test_run_id"]
            for one in plan
            if one.get("sweeps") and one.get("sweeps_outside") == one.get("sweeps")
        ]
        # **평균한 결과를 본다**(2026-11-15, VOC 48) — 화면의 미리보기와 같은 서버 계산이다.
        # 전에는 표마다의 범위만 보여, 방식이 시험 모양과 안 맞아도(보간한 줄 · 한 시편뿐인 줄)
        # 만들어 봐야 알았다. 표가 아직 없는 시험이 있으면 못 본다 — 표부터 만들어야 한다.
        seen: dict[str, Any] | None = None
        if not building:
            got = await _send(
                ctx,
                "POST",
                "/fitting/cards/dma-temperature/preview",
                {
                    "modulus_table_ids": [one["modulus_table_id"] for one in plan],
                    "poisson_ratio": poisson_ratio,
                    "average": average,
                },
            )
            seen = (
                {"error": got.get("error")}
                if "error" in got
                else {
                    "rows": len(got.get("rows") or []),
                    "rows_by_sample_count": got.get("rows_by_sample_count"),
                    "lot_count": got.get("lot_count"),
                    "cautions": got.get("cautions") or [],
                    "notes": got.get("notes") or [],
                }
            )
        return {
            "dry_run": True,
            "frequency_hz": frequency_hz,
            "tables": plan,
            "will_create": body,
            **({"average_preview": seen} if seen is not None else {}),
            "note": (
                f"{frequency_hz:g} Hz 는 시험 {len(blocked)}건의 모든 스윕 범위 밖입니다 — 표를 못 "
                "만듭니다. `all_sweeps_reach_hz` 안에서 고르세요."
                if blocked
                else (
                    f"표가 없는 시험 {building}건은 넣을 때 {frequency_hz:g} Hz 로 표를 만듭니다. "
                    if building
                    else ""
                )
                + "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 만들어도 초안입니다."
            ),
        }
    ids: list[str] = []
    for one in plan:
        if one["modulus_table_id"]:
            ids.append(one["modulus_table_id"])
            continue
        made = await _send(
            ctx,
            "POST",
            f"/viscoelastic/runs/{one['test_run_id']}/modulus-tables",
            {"frequency_hz": frequency_hz},
        )
        if "error" in made:
            return {**made, "test_run_id": one["test_run_id"], "built_tables": ids}
        ids.append(made["id"])
    card = await _send(
        ctx, "POST", "/fitting/cards/dma-temperature", {**body, "modulus_table_ids": ids}
    )
    if "error" in card:
        # 만든 표는 남는다 — 불변이고 다시 쓰인다. 무엇이 막았는지만 옮긴다.
        return {**card, "modulus_table_ids": ids}
    return {**_card_summary(card), "modulus_table_ids": ids}


@mcp.tool()
async def create_card_from_tests(
    ctx: Context,
    material_id: str,
    test_type: str,
    orientation: str,
    label: str,
    family: str | None = None,
    test_run_ids: list[str] | None = None,
    poisson_ratio: float | None = None,
    density: float | None = None,
    resample_points: int | None = 50,
    resample_method: str = "curvature",
    basis: str | None = None,
    basis_method: str | None = None,
    basis_k: float | None = None,
    extrapolate_to: float | None = None,
    blend_with: str | None = None,
    blend_weight: float | None = None,
    note: str | None = None,
    dry_run: bool = True,
    temperature_k: float | str | None = None,
) -> dict[str, Any]:
    """시험에서 나온 값으로 **물성 카드(초안)** 를 만든다.

    **기본이 미리보기(dry_run=True)다.** 그리고 카드는 **언제나 초안으로** 생긴다 —
    확정은 따로 `set_card_status(card_id, "publish")` 로 한다(미리보기를 사람에게 보인 뒤).

    ## `preview_card_fit` 을 먼저 거쳐라

    식을 고르는 일은 이 도구가 하면 안 된다. 미리보기로 후보를 보이고 **사람이
    고른 식**을 `family` 로 넘겨라.

    **`family` 를 비우면 표만 저장한다.** 그것이 나쁜 선택이 아니다 — 많은 솔버가
    식보다 표를 그대로 받고, 식이 안 맞는 재료에서는 표가 더 정확하다. 사람이
    식을 안 골랐으면 비워 두고 그 사실을 말해라.

    ## 채우지 마라

    `poisson_ratio` 는 **인장시험이 주지 않는 값이다.** 모르면 비워 둔다 — 0.3 으로
    채우면 그것이 측정값인지 기본값인지 나중에 아무도 모른다. `density` 도 같다.

    ## `density` 는 SI(kg/m³) 다 — 화면의 숫자를 옮기지 마라

    `get_material` 도 밀도를 SI 로 준다(`basics.density`, 강판이 `7850`) — 그 값이면
    된다. **화면은 tonne/mm³ 로 보여 준다**(강판이 `7.85e-9`) — 사람이 화면 숫자를
    불러 주면 그대로 넘기지 말고 `convert_unit` 에 시켜라. 그대로 넘기면 서버가 범위
    밖(0.5~50,000)이라고 거절한다. 대개는 비워 두면 된다 — 재료·시료에 적힌 밀도를
    카드가 알아서 물려받는다.

    `test_run_ids` 를 주면 그 시험들만 쓴다. 비우면 채택된 것 전부 — 카드는 자기가
    무엇으로 나왔는지 들고 있으므로(`source.test_run_ids`), 「10건짜리」와 「8건
    짜리」를 나란히 두고 견줄 수 있다.

    ## 소성 표는 기본 **곡률 50점**으로 줄여 굳힌다(까닭은 안내 `cards`)

    `resample_method`(기본 `curvature` · `log` · `uniform` · `keep_source`) · `resample_points`
    (기본 50, 화면과 같다). **측정 그대로**는 `resample_points=None`. 줄인 것은 카드 근거
    (`source.resample`)와 덱 머리글에 남는다. 소성 표가 없는 식(초탄성·유변)에는 걸지 않는다.

    `basis` — 대표 곡선: `mean`(기본) · `median` · `upper` · `lower`. 상·하한은 `basis_method`
    (`sd` 는 `basis_k` 필수 · `tolerance` · `envelope` · `specimen`)를 함께. **어느 것을 쓸지는
    해석 목적이 정한다(강도 평가는 하한 …) — 고르지 말고 사람에게 물어라.**
    미리보기(`preview_card_fit`)와 **같은 기준**을 넘겨라 — 기준은 카드 근거에 남는다.

    `extrapolate_to`(진소성변형률, 무차원) — 소성 표를 그 변형률까지 식으로 늘린다. **기본값이
    없다**(비우면 측정 구간 그대로) — 얼마까지인지는 해석이 정하니 사람에게 묻는다.
    `blend_with` · `blend_weight`(0~1, `family` 쪽 비중)는 두 식을 섞는다. 셋 다 `family` 가
    있어야 하고, `preview_card_fit` 에서 본 값 그대로 넘긴다. `note` 는 카드 메모.
    """
    if not family and (extrapolate_to is not None or blend_with):
        # 서버는 식 없는 외삽을 거절하고, 식 없는 혼합은 **조용히 뺀다** — 여기서 먼저 말한다.
        return {
            "error": "`extrapolate_to` · `blend_with` 는 식(`family`)을 골라야 건다 — "
            "표만 저장하면 늘리거나 섞을 근거가 없습니다."
        }
    body: dict[str, Any] = {
        "material_id": material_id,
        "test_type_key": test_type,
        "orientation": orientation,
        "test_run_ids": test_run_ids,
        "label": label,
        "family": family,
        "poisson_ratio": poisson_ratio,
        "density": density,
        "basis": _curve_basis(basis, basis_method, basis_k),
        **_temperature_field(temperature_k),
    }
    # **준 것만** 싣는다 — 안 주면 전과 같은 본문이다(서버 기본도 「없음」).
    for name, value in (
        ("extrapolate_to", extrapolate_to),
        ("blend_with", blend_with),
        ("blend_weight", blend_weight),
        ("note", note),
    ):
        if value is not None:
            body[name] = value
    if resample_points:
        # 소성 표를 만드는 식(hardening)일 때만 — 서버가 다른 블록에는 거절한다.
        block = "hardening"
        if family:
            families = await _get(ctx, "/fitting/families")
            if isinstance(families, list):
                found = next((one for one in families if one.get("key") == family), None)
                block = str((found or {}).get("block") or "hardening")
        if block == "hardening":
            body["resample_method"] = resample_method
            body["resample_points"] = resample_points
    if dry_run:
        return {
            "dry_run": True,
            "will_create": {key: value for key, value in body.items() if value is not None},
            "note": (
                "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. **초안으로 생깁니다** —"
                " 확정은 set_card_status 로 따로 합니다."
                + ("" if family else " 식을 안 골랐으므로 표만 저장됩니다.")
            ),
        }
    made = await _send(ctx, "POST", "/fitting/cards", body)
    if isinstance(made, dict) and "error" not in made:
        made = dict(made)
        made["note"] = (
            "**초안으로 만들었습니다.** 덱으로 뽑아 볼 수는 있지만 덱 머리에"
            " 「초안」 이 박힙니다 — 확정하려면 set_card_status(card_id, \"publish\")"
            " 의 미리보기를 사람에게 보이고 확인받으세요."
        )
    return made


@mcp.tool()
async def create_declared_card(
    ctx: Context,
    material_id: str,
    label: str,
    synthesize_plastic: bool = False,
    block_keys: list[str] | None = None,
    poisson_ratio: float | None = None,
    density: float | None = None,
    parameter_set_ids: list[str] | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """적어 둔 값만으로 **물성 카드(초안)** 를 만든다 — 시험이 없는 재료의 길.

    **언제나 초안(draft)으로 만들어진다.** 확정은 `set_card_status` 로 따로 한다 —
    확정된 카드로는 해석이 돌아가므로 미리보기를 사람에게 보이고 확인받은 뒤에.

    `synthesize_plastic=True` 면 선언 스칼라(항복·인장·연신율)로 **소성 곡선을
    지어** 싣는다. 지어낸 표라는 사실이 카드 근거와 덱 각주에 남지만, 사람에게도
    반드시 그렇게 전한다.

    **기본이 미리보기(dry_run=True)다** — 무엇이 실릴지 먼저 본다.

    ## `block_keys` — 탄성 · 열물성 말고 **다른 항목란**을 함께 싣는다

    탄성 · 열물성은 늘 실린다. 그 밖의 항목란(화면에서 만든 것 포함 — 예: 특정 해석
    프로그램 전용 물성)은 **골라야** 실린다. 미리보기의 `fillable` 이 고를 수 있는 것과
    그 칸에 닿는 값이다 — 거기 있는 `key` 를 넘긴다. **안 고르면 그 값은 카드에 없고, 그
    값을 쓰는 해석용 정의는 아무것도 못 그린다.** 사용자가 어느 해석용 정의를 쓰려는지
    알면 그 정의가 가리키는 항목란을 고른다.

    `fillable` 에 없으면 그 항목란에 닿는 선언 값이 없는 것이다 — 선언 물성 항목이 그
    항목란 칸의 물성 키에 이어져 있는지(물성 매핑) 사람에게 확인하게 한다. 짐작으로 잇지
    않는다.

    `poisson_ratio` · `density`(**SI kg/m³**)는 재료 값 대신 카드에 쓸 값 — 비우면 재료 값이고,
    지어 넣지 않는다. `parameter_set_ids` 는 **이 재료의 모델 파라미터 벌**(`get_parameter_sets`
    의 `sets[].id`)을 카드에 인용해 싣는다(단위는 그 항의 원래 단위 그대로). `note` 는 카드 메모.
    """
    preview = await _get(
        ctx,
        "/fitting/cards/declared/preview",
        {"material_id": material_id, "synthesize_plastic": synthesize_plastic},
    )
    if "error" in preview:
        return preview
    synthetic = preview.get("synthetic") or {}
    fillable = preview.get("fillable") or []
    choosable = {str(one.get("key")) for one in fillable}
    unknown = [key for key in block_keys or [] if key not in choosable]
    if unknown:
        return {
            "error": f"이 재료의 선언 값으로 채울 수 없는 항목란입니다: {', '.join(unknown)}",
            "fillable": [one.get("key") for one in fillable],
            "hint": "그 항목란 칸의 물성 키에 선언 물성 항목이 이어져 있는지 물성 매핑을 확인하게 하세요.",
        }
    plan = {
        "material": preview.get("material_name"),
        "blocks": [*(preview.get("blocks") or []), *(block_keys or [])],
        "fillable": [
            {
                "key": one.get("key"),
                "label": one.get("label"),
                "chosen": one.get("key") in (block_keys or []),
                "slots": [
                    {
                        "key": slot.get("key"),
                        "label": slot.get("label"),
                        "value_si": slot.get("value"),
                        "unit": slot.get("si_unit"),
                    }
                    for slot in one.get("slots") or []
                ],
            }
            for one in fillable
        ],
        "values": [
            {
                "label": one.get("label"),
                "value_si": one.get("value"),
                "unit": one.get("si_unit"),
                "origin": one.get("source"),
            }
            for one in preview.get("values", [])
        ],
    }
    if synthesize_plastic:
        if not synthetic.get("ok"):
            return {"error": f"소성 표를 합성할 수 없습니다: {synthetic.get('why')}"}
        plan["synthetic_plastic"] = {
            "model": synthetic.get("model"),
            "points": synthetic.get("points"),
            "caveat": f"합성 — 실측이 아니다. {synthetic.get('note')}",
        }
    # 미리보기의 `values` 는 재료 값이다 — 준 값은 카드에서 그것을 대신한다.
    given = {
        key: value
        for key, value in (("poisson_ratio", poisson_ratio), ("density", density))
        if value is not None
    }
    if given:
        plan["given_si"] = given
    if note is not None:
        # `note` 칸은 아래의 안내문이 쓴다 — 카드에 붙을 메모는 이름을 달리한다.
        plan["card_note"] = note
    if parameter_set_ids:
        sets = await _get(ctx, f"/materials/{material_id}/parameter-sets")
        if isinstance(sets, dict) and "error" in sets:
            return sets
        by_id = {str(one.get("id")): one for one in (sets if isinstance(sets, list) else [])}
        missing = [one for one in parameter_set_ids if str(one).strip().lower() not in by_id]
        if missing:
            return {
                "error": f"이 재료에 없는 파라미터 벌입니다: {', '.join(missing)}",
                "sets": [
                    {"id": key, "label": one.get("label"), "model": one.get("model")}
                    for key, one in by_id.items()
                ],
                "hint": "문헌의 벌이면 `adopt_parameter_set` 으로 이 재료에 먼저 받아 온다.",
            }
        plan["parameter_sets"] = [
            {
                "id": one,
                "label": by_id[str(one).strip().lower()].get("label"),
                "model": by_id[str(one).strip().lower()].get("model"),
            }
            for one in parameter_set_ids
        ]
    if dry_run:
        plan["dry_run"] = True
        plan["note"] = "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 카드는 초안으로 생깁니다."
        return plan

    body: dict[str, Any] = {
        "material_id": material_id,
        "label": label,
        "synthesize_plastic": synthesize_plastic,
        "block_keys": block_keys or [],
        **given,
    }
    if parameter_set_ids:
        body["parameter_set_ids"] = parameter_set_ids
    # **준 것만** 싣는다 — 안 주면 전과 같은 본문이다(VOC 42).
    if note is not None:
        body["note"] = note
    made = await _send(ctx, "POST", "/fitting/cards/declared", body)
    if "error" in made:
        return made
    out = _card_summary(made)
    out["note"] = "초안으로 만들어졌다 — 확정은 set_card_status(card_id, \"publish\") 로."
    return out


#: 카드 상태를 옮기는 길 — (지금 상태로 허용되는 것, 사람에게 할 말).
_CARD_MOVES: dict[str, tuple[tuple[str, ...], str]] = {
    "publish": (
        ("draft",),
        "확정하면 덱 머리의 「초안」 이 사라지고, BOM 덱이 이 재료의 카드로 **이것을 먼저** 쓴다.",
    ),
    "deprecate": (
        ("published",),
        "사용 중지하면 목록에 「쓰지 마세요」 로 남고 BOM 덱이 더는 고르지 않는다. 지우지는 않는다.",
    ),
    "restore": (
        ("deprecated",),
        "사용 중지한 카드를 **초안으로** 되살린다 — 다시 쓰려면 확정을 다시 받는다.",
    ),
}


@mcp.tool()
async def set_card_status(
    ctx: Context, card_id: str, action: str, dry_run: bool = True
) -> dict[str, Any]:
    """물성 카드의 상태를 옮긴다 — `publish`(초안 → 확정) · `deprecate`(확정 → 사용 중지) ·
    `restore`(사용 중지 → 초안). 지우는 도구는 없다. **셋 다 자료 관리자만**(서버가 판정).

    기본이 미리보기(카드 · 재료 · 상태 · `warnings`) — **사람에게 그대로 보이고 「그대로」 를
    들은 뒤** `dry_run=False`. 확정 카드가 공식 물성으로 다른 시스템에 넘어간다: 경고(외삽 ·
    네킹 · 합성 · 표본 1)는 빼지 말고 옮긴다.
    """
    move = _CARD_MOVES.get(action)
    if move is None:
        return {"error": f"모르는 동작입니다: {action}", "allowed": list(_CARD_MOVES)}
    allowed_from, effect = move
    resolved = await _resolve_card(ctx, card_id, write=True)
    if isinstance(resolved, dict):
        return resolved
    card = await _get(ctx, f"/fitting/cards/{resolved}")
    if isinstance(card, dict) and "error" in card:
        return card
    status = str(card.get("status") or "")
    if status not in allowed_from:
        return {
            "error": f"지금 상태({status})에서는 {action} 할 수 없습니다.",
            "allowed_from": list(allowed_from),
        }
    summary = _card_summary(card)
    if dry_run:
        # **토큰 주인이 할 수 있는지 미리 말한다**(2026-10-16 AI 평가) — 모르면 AI 는 자료 관리자인
        # 사람에게도 「화면에서 확정 요청을 누르세요」 라고만 답했다. 판정은 여전히 서버가 한다.
        steward = await _token_owner_is_steward(ctx)
        return {
            "dry_run": True,
            "card": summary,
            "material": card.get("material_name"),
            # 카드를 지을 때 남긴 경고(외삽 · 네킹 · 합성 …)와 서버가 짚은 문제 — 빼지 말고 옮긴다.
            "warnings": _source_warnings(card),
            "problem": card.get("problem"),
            "will": f"{status} → {action}",
            "effect": effect,
            "token_owner_can": steward,
            "note": (
                "이 미리보기를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
                if steward
                else "토큰 주인이 자료 관리자가 아니라 서버가 거절한다 — request_review(card_id)"
                " 로 자료 관리자에게 확정을 부탁할 수 있다고 안내하세요."
            ),
        }
    # 경로를 글자 그대로 — `test_mcp_writes_audited` 가 읽어 감사를 대조한다.
    if action == "publish":
        done = await _send(ctx, "POST", f"/fitting/cards/{resolved}/publish")
    elif action == "deprecate":
        done = await _send(ctx, "POST", f"/fitting/cards/{resolved}/deprecate")
    else:
        done = await _send(ctx, "POST", f"/fitting/cards/{resolved}/restore")
    if isinstance(done, dict) and "error" in done:
        return done
    return {**_card_summary(done), "note": f"{action} 했습니다. {effect}"}


async def _token_owner_is_steward(ctx: Context) -> bool:
    """토큰 주인이 자료 관리자(또는 시스템 관리자)인가 — 확정 · 승인을 직접 할 수 있나."""
    me = await _get(ctx, "/auth/me")
    return isinstance(me, dict) and bool(me.get("is_system_admin") or me.get("is_data_manager"))


@mcp.tool()
async def add_card_remark(
    ctx: Context, card_id: str, comment: str, dry_run: bool = True
) -> dict[str, Any]:
    """카드에 코멘트를 남긴다 — 검토 의견 · 확정하지 않는 사유. **알림이 바로 나가고 거둘 수
    없다**(만든 사람 · 확정 요청자). 문구는 **사람이 불러 준 것만** — 미리보기를 **사람에게 그대로
    보이고 「그대로」 를 들은 뒤** `dry_run=False`. 「남겨 줘」 는 미리보기의 허락이지 실행의
    허락이 아니다.
    """
    text = (comment or "").strip()
    if not text:
        return {"error": "코멘트가 비었습니다."}
    resolved = await _resolve_card(ctx, card_id, write=True)
    if isinstance(resolved, dict):
        return resolved
    card = await _get(ctx, f"/fitting/cards/{resolved}")
    if isinstance(card, dict) and "error" in card:
        return card
    if dry_run:
        return {
            "dry_run": True,
            "card": _card_summary(card),
            "will_add": text,
            "notifies": "카드를 만든 사람 · 확정을 요청한 사람(토큰 주인 제외)",
            "note": "문구를 사람에게 그대로 보이고 「그대로」 를 들은 뒤 dry_run=False 로 다시 "
            "부르세요 — 알림은 거둘 수 없다. 카드에는 토큰 주인의 이름과 「AI(MCP) 경유」 가 "
            "함께 남는다.",
        }
    done = await _send(ctx, "POST", f"/fitting/cards/{resolved}/remarks", {"comment": text})
    if isinstance(done, dict) and "error" in done:
        return done
    return {"added": True, "card": _card_summary(card), "remark_id": done.get("id")}


@mcp.tool()
async def request_review(
    ctx: Context,
    card_id: str | None = None,
    material_id: str | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """자료 관리자에게 부탁한다 — `card_id` 면 초안 카드의 확정 요청(하루 한 번), `material_id`
    면 그 재료 · 시료의 승인 대기 선언 값의 승인 요청. 알림만 간다(상태는 그대로). 미리보기가
    기본이고, 토큰 주인이 자료 관리자면 부탁 대신 직접 할 수 있다고 알려 준다.
    """
    if bool(card_id) == bool(material_id):
        return {"error": "card_id 나 material_id 중 하나만 주세요."}
    steward = await _token_owner_is_steward(ctx)
    # 자료 관리자에게는 부탁할 까닭이 없다 — 그 사람이 직접 한다(2026-10-16 AI 평가).
    direct = (
        "토큰 주인이 자료 관리자다 — 부탁 대신 직접 할 수 있다고 먼저 말하라"
        " (카드는 set_card_status, 선언 값 승인은 화면)."
    )
    ask = "부탁할 내용을 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
    if card_id:
        resolved = await _resolve_card(ctx, card_id, write=True)
        if isinstance(resolved, dict):
            return resolved
        card = await _get(ctx, f"/fitting/cards/{resolved}")
        if isinstance(card, dict) and "error" in card:
            return card
        if card.get("status") != "draft":
            return {"error": f"초안만 확정을 요청할 수 있습니다 — 지금 {card.get('status')}."}
        if dry_run:
            return {
                "dry_run": True,
                "card": _card_summary(card),
                "warnings": _source_warnings(card),
                "will": "자료 관리자에게 확정 요청 알림 · 카드에 「확정 요청」 기록",
                "token_owner_is_steward": steward,
                # 자료 관리자여도 확인 없이 보내지 않는다 — 전에는 이 가지에서 확인 문장이 빠졌다.
                "note": f"{direct} {ask}" if steward else ask,
            }
        done = await _send(
            ctx, "POST", f"/fitting/cards/{resolved}/request-publish", {"note": note}
        )
        if isinstance(done, dict) and "error" in done:
            return done
        return {
            "requested": True,
            "notified": done.get("notified"),
            "card": _card_summary(done.get("card") or card),
        }
    found = await _resolve_material(ctx, str(material_id), write=True)
    if isinstance(found, dict):
        return found
    if dry_run:
        material = await _get(ctx, f"/materials/{found}")
        if isinstance(material, dict) and "error" in material:
            return material
        waiting = [
            {
                "item": row.get("item"),
                "tier": row.get("quality_tier"),
                "tier_if_approved": row.get("tier_if_approved"),
                "reference": row.get("reference"),
            }
            for row in material.get("declared_properties") or []
            if not row.get("approval")
            and (row.get("tier_if_approved") or 4) < (row.get("quality_tier") or 4)
        ]
        # **수는 서버가 센 것으로**(2026-10-16) — 재료 쪽만 세면 시료 · 밀시트 값이 빠진다.
        status = await _get(ctx, f"/materials/{found}/declared/approval-request")
        status = status if isinstance(status, dict) and "error" not in status else {}
        return {
            "dry_run": True,
            "material": material.get("record_name"),
            "pending_total": status.get("pending"),
            "waiting_on_material": waiting,
            "last_request": status.get("last"),
            "next_allowed_at": status.get("next_allowed_at"),
            "will": "자료 관리자에게 승인 요청 알림 · 요청 기록(같은 재료는 하루 한 번)",
            "token_owner_is_steward": steward,
            "note": direct if steward else ask,
        }
    done = await _send(
        ctx, "POST", f"/materials/{found}/declared/request-approval", {"note": note}
    )
    if isinstance(done, dict) and "error" in done:
        return done
    return {"requested": True, "pending": done.get("pending"), "notified": done.get("notified")}

# ── 사내 물성 들이기 (2026-09-30) ─────────────────────────────────────────────
#
# 해석 프로그램 전용 물성(예: eCAE)을 카드와 덱까지 보내는 사슬이다:
#
#     물성 키(문헌 물성)   add_catalog_property        `local.…` — 이미 있으면 그것을 쓴다
#     사내 물성 항목        add_property_item           재료에 적을 때 고르는 이름 · 차원
#     물성 연결            link_property_item          항목 ↔ 물성 키
#     카드 항목란          save_card_block             카드가 담는 칸 — 칸마다 물성 키
#     값 적기              set_declared_values         재료에 선언 값
#     카드 · 덱            create_declared_card(block_keys) → save_export_profile
#
# 셋째 · 넷째는 **시스템 관리자 토큰**일 때만 된다(서버가 막는다). 모두 미리보기가 기본이고,
# 저장하면 변경 이력에 「AI 경유」 로 남는다.


@mcp.tool()
async def list_property_items(ctx: Context, level: str | None = None) -> dict[str, Any]:
    """**사내 물성 항목** — 재료 · 시료에 선언 값을 적을 때 고르는 이름과 그 차원 · 단위.

    새 항목을 만들기 전에 **반드시 본다** — 같은 물성이 다른 이름으로 이미 있으면 그것을 쓴다
    (「마찰계수」 가 있는데 「eCAE 마찰계수」 를 또 만들면 값이 둘로 갈린다). `level` 은
    `재료` · `시료`.

    항목마다 `description`(**정의문**)과 `property_key` 가 붙는다 — 같은 물성으로 이어진 문헌
    물성 키와 그 키의 정의문이다. 뜻은 그 키 한 곳에 있다. 이름이 비슷한 항목을 고를 때 읽고,
    비어 있으면(이어진 키가 없거나 경도처럼 척도마다 키가 다르면) 그렇다고 말한다.
    """
    got = await _get(ctx, "/materials/property-items", {"level": level} if level else None)
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    return {"count": len(rows), "items": rows}


@mcp.tool()
async def add_property_item(
    ctx: Context,
    name: str,
    dimension: str = "dimensionless",
    symbol: str | None = None,
    level: str = "재료",
    scales: str | None = None,
    condition: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """**사내 물성 항목**을 더한다 — 재료에 선언 값을 적을 때 고르는 이름이 된다.

    먼저 `list_property_items` 로 같은 물성이 있는지 본다. 이름이 이미 있으면(별칭 포함)
    **새로 만들지 않고 그것을 돌려준다** — 그때 차원 · 기호는 안 바뀐다(바꾸는 것은 화면의
    관리자 일이다).

        dimension   차원 이름(예: `stress` · `dimensionless` · `density`). 값을 넣을 때
                    단위가 이것으로 검사된다 — 틀리면 「비열 자리에 열전도율」 이 막히지 않는다.
                    모르는 이름이면 서버가 고를 수 있는 것 전부를 알려 준다
        symbol      덱과 화면에 쓰는 기호(`mu` · `E`)
        level       `재료`(Grade 가 같으면 같은 값) · `시료`(로트마다 다른 값)
        scales      단위가 아니라 **척도**인 물성(경도)만 — `HV, HB`. 보통 비운다
        condition   값이 무엇에 따라 변하나 — `온도`(비우면) · `주파수`(유전율 · 유전손실) ·
                    `파장`(굴절률). 고르면 값을 적을 때 그 축(`frequency_hz` · `wavelength_m`)을 받는다

    **차원을 짐작하지 마라** — 사용자에게 그 물성의 단위를 물어 차원을 정한다. 기본값
    `dimensionless`(무차원)를 그대로 두면 단위 있는 값을 적을 때 막힌다.
    """
    attributes: dict[str, Any] = {"dimension": dimension, "level": level}
    if symbol:
        attributes["symbol"] = symbol
    if scales:
        attributes["scales"] = scales
    if condition:
        if condition not in ("온도", "주파수", "파장"):
            return {"error": "condition 은 온도 · 주파수 · 파장 중 하나입니다.", "given": condition}
        attributes["condition"] = condition
    existing = await _get(ctx, "/materials/property-items")
    rows = existing if isinstance(existing, list) else []
    same = next((one for one in rows if str(one.get("item")) == name.strip()), None)
    if same is not None:
        return {
            "exists": True,
            "item": same,
            "note": "이미 있는 항목이다 — 새로 만들지 않고 이것을 쓴다. 차원 · 기호가 다르면 "
            "사람에게 알린다(고치는 것은 화면의 관리자 일).",
        }
    if dry_run:
        return {
            "dry_run": True,
            "will_create": {"name": name.strip(), "attributes": attributes},
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 모든 재료의 피커에 선다.",
        }
    # 경로 인자를 변수로 둔다 — 감사 검사(`test_mcp_writes_audited`)가 백엔드 경로
    # `/vocabularies/{slug}/terms` 와 짝지을 수 있게.
    axis = "property_item"
    return await _send(
        ctx,
        "POST",
        f"/vocabularies/{axis}/terms",
        {"value": name.strip(), "attributes": attributes},
    )


@mcp.tool()
async def link_property_item(
    ctx: Context,
    item: str,
    property_key: str,
    scale: str | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """사내 물성 항목을 **물성 키에 잇는다** — 적어 둔 값이 카드 칸 · 값 찾기에 닿는 길.

    **가장 조용히 틀리는 자리다.** 한 줄이 모든 재료에 먹고, 잘못 이으면 숫자가 그럴듯한
    채로 다른 물성 자리에 실린다(「탄성계수」 를 전단탄성계수 키에 이으면 덱의 E 자리에 G).

        잇는다    항목과 키가 **같은 물성**일 때만 — 이름 · 정의 · 단위가 맞는지 본다
        묻는다    뜻이 조금이라도 갈리면(비슷한 이름의 다른 물성) 사용자에게 확인받는다

    미리보기(`dry_run=True`)가 서버의 **연결 후보**에 이 짝이 있는지(`server_suggested`)를
    알려 준다 — 서버는 이름 · 별칭 · 기호가 정확히 같고 차원이 맞는 것만 후보로 올린다.
    후보에 없는 짝이면 왜 같은 물성인지 사용자에게 설명하고 확인받은 뒤 잇는다. 차원이
    다르면 서버가 거절한다. **시스템 관리자 토큰**이어야 한다.
    """
    mapping = await _get(ctx, "/catalog/properties/mapping")
    if isinstance(mapping, dict) and "error" in mapping:
        return mapping
    suggestions = mapping.get("suggestions") or [] if isinstance(mapping, dict) else []
    suggested = any(
        one.get("item") == item
        and one.get("property_key") == property_key
        and (one.get("scale") or None) == (scale or None)
        for one in suggestions
    )
    body: dict[str, Any] = {
        "item": item,
        "property_key": property_key,
        "kind": "same_as",
        "scale": scale,
        "note": note,
    }
    if dry_run:
        return {
            "dry_run": True,
            "will_link": body,
            "server_suggested": suggested,
            "note": (
                "서버의 연결 후보에 있는 짝이다."
                if suggested
                else "서버의 연결 후보에 **없는** 짝이다 — 같은 물성인 근거를 사용자에게 "
                "설명하고 확인받은 뒤 dry_run=False 로 부르세요."
            ),
        }
    return await _send(ctx, "POST", "/catalog/properties/links", body)


@mcp.tool()
async def save_card_block(
    ctx: Context,
    key: str,
    label: str,
    produces: list[dict[str, Any]],
    help: str | None = None,
    rows: list[dict[str, Any]] | None = None,
    overwrite: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """**카드 항목란**을 만든다 — 카드가 담는 칸 묶음. 해석 프로그램 전용 물성의 자리다.

    먼저 `list_card_blocks` 로 이미 맞는 항목란이 있는지 본다. **키는 한 번 카드에 값이
    담기면 못 바꾼다**(덱 정의가 `키.칸` 으로 가리킨다) — 영소문자 · 숫자 · 밑줄, 점 없이.

        produces   담는 값들 — `[{"key": "friction", "label": "마찰계수", "si_unit": "1",
                   "property_key": "local.friction_coefficient", "help": "…"}]`
                   `si_unit` 은 **SI 정본**(Pa · 1 · K). `property_key` 를 이어 둬야 재료의
                   선언 값이 이 칸을 채운다 — 서버가 키가 실재하는지, 칸 단위와 차원이 같은지
                   검사한다
        rows       표가 있으면 그 열(같은 모양). 보통 비운다
        overwrite  같은 키가 있을 때 **고친다** — 담는 모양이 바뀌면 판이 오른다.
                   `help` · `rows` 를 안 주면 있던 것을 둔다(지우려면 "" · [])

    **시스템 관리자 토큰**이어야 한다. 전 부서의 카드 모양이 되므로 칸 이름 · 단위를 사용자에게
    보여 주고 확인받은 뒤 저장한다.
    """
    listed = await _get(ctx, "/fitting/block-definitions")
    if isinstance(listed, dict) and "error" in listed:
        return listed
    existing = next(
        (one for one in (listed if isinstance(listed, list) else []) if one.get("key") == key),
        None,
    )
    # **안 준 것은 안 보낸다**(2026-10-04). 고칠 때(PATCH) 서버는 안 보낸 칸만 그대로 두고 빈 글 ·
    # 빈 목록은 값으로 받는다(`fitting/blocks.update`) — 전에는 안 준 `help` 를 "" 로, `rows` 를 [] 로
    # 보내서 overwrite=True 한 번에 그 항목란의 설명과 표 열이 지워졌다. 만들 때는 서버 기본이 같다.
    body: dict[str, Any] = {"label": label, "produces": produces}
    if help is not None:
        body["help"] = help
    if rows is not None:
        body["rows"] = rows
    if existing is not None and not overwrite:
        return {
            "error": f"'{key}' 항목란이 이미 있습니다({existing.get('label')}).",
            "existing": {
                "produces": existing.get("produces"),
                "version": existing.get("version"),
            },
            "hint": "그것을 쓰거나, 고치려면 사용자에게 확인하고 overwrite=True 로 다시 부르세요.",
        }
    if dry_run:
        return {
            "dry_run": True,
            "will": "update" if existing is not None else "create",
            "will_save": {"key": key, **body},
            **(
                {"keeps": [name for name in ("help", "rows") if name not in body]}
                if existing is not None
                else {}
            ),
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 전 부서 카드의 모양이 된다.",
        }
    if existing is not None:
        return await _send(ctx, "PATCH", f"/fitting/block-definitions/{existing['id']}", body)
    return await _send(ctx, "POST", "/fitting/block-definitions", {"key": key, **body})


#: 선언 값의 출처 — 서버가 이 밖의 것은 거절한다(`materials/declared.SOURCES`).
DECLARED_SOURCES = ("literature", "standard", "datasheet", "millsheet", "estimate")
#: 항목 한 줄에 **하나만** 실리는 칸 — (도구가 받는 이름, 서버로 보내는 이름). 점마다 다를 수
#: 없으므로 같은 항목의 줄끼리 달라서는 안 된다(`set_declared_values`).
DECLARED_ROW_FIELDS = (
    ("unit", "input_unit"),
    ("scale", "scale"),
    ("source", "source"),
    ("reference", "reference"),
    # 선팽창계수 표의 할선 기준 온도 θ₀(K) — 표 한 장에 하나다(2026-10-08 부터 MCP 로도 적는다).
    ("secant_reference_k", "secant_reference_k"),
)


@mcp.tool()
async def set_declared_values(
    ctx: Context,
    material_id: str,
    values: list[dict[str, Any]],
    dry_run: bool = True,
) -> dict[str, Any]:
    """재료에 **선언 값**(적어 두는 물성)을 적는다 — 시험이 아니라 문서 · 사내 기준에서 온 값.

    문헌 카탈로그의 값이면 이것 말고 `adopt_catalog_values` 를 쓴다(출처가 함께 온다).

        values   `[{"item": "마찰계수", "value": 0.15, "unit": "1", "source": "standard",
                   "reference": "eCAE 사내 기준 v3"}]`
                 · `item` 은 `list_property_items` 의 이름 — 없으면 먼저 `add_property_item`
                 · `unit` 은 그 값의 단위(비우면 그 항목의 SI 정본). **네가 환산하지 마라** —
                   사용자가 준 단위 그대로 넘기면 서버가 SI 로 바꾼다
                 · 온도마다 값이 있으면 같은 `item` 을 여러 줄로, `temperature_k` 를 붙여서 —
                   그 줄들의 `unit` · `scale` · `source` · `reference` 는 같아야 한다
                 · **주파수 · 파장을 타는 항목**(유전율 · 유전손실 · 굴절률 — `list_property_items`
                   의 `condition_key`)은 `frequency_hz` · `wavelength_m`(SI)를 붙인다 — 온도를
                   붙이면 거절된다. 측정 온도는 줄마다 같은 `temperature_k` 로 적을 수 있다
                 · `source` 는 literature · standard · datasheet · millsheet · estimate
                 · `reference` 는 근거(문서 이름 · 판) — **비우지 않는다**
                 · 선팽창계수의 할선 기준 온도 θ₀ 는 `secant_reference_k`(K) — 줄마다 같게

    같은 `item` 이 이미 있으면 **덮어쓴다** — 미리보기에서 무엇이 바뀌는지 먼저 본다.
    """
    resolved = await _resolve_material(ctx, material_id, write=True)
    if isinstance(resolved, dict):
        return resolved
    material_id = resolved
    bad = [one for one in values if one.get("source") not in DECLARED_SOURCES]
    if bad:
        return {
            "error": f"출처는 {', '.join(DECLARED_SOURCES)} 중 하나여야 합니다.",
            "rows": bad,
        }
    grouped: dict[str, dict[str, Any]] = {}
    for one in values:
        item = str(one.get("item") or "").strip()
        if not item or one.get("value") is None:
            return {"error": "줄마다 item 과 value 가 있어야 합니다.", "row": one}
        first = grouped.get(item)
        if first is not None:
            # **한 항목의 줄은 단위 · 척도 · 출처 · 근거가 같아야 한다**(2026-10-04). 서버에는
            # 항목마다 한 줄(`input_unit` 하나)로 가서, 전에는 첫 줄 것만 남고 뒷줄의 단위가 말없이
            # 버려졌다 — 206 GPa 다음 줄의 170000 MPa 가 170000 GPa 로 저장됐다. 섞여 오면 고르지
            # 않고 돌려보낸다.
            mixed = [
                name
                for name, field in DECLARED_ROW_FIELDS
                if str(one.get(name) or "").strip() != str(first[field] or "").strip()
            ]
            if mixed:
                return {
                    "error": f"'{item}' 의 줄끼리 {' · '.join(mixed)} 이(가) 다릅니다 — 한 항목의 "
                    "값은 한 단위 · 척도 · 출처 · 근거로 적습니다.",
                    "first": {name: first[field] for name, field in DECLARED_ROW_FIELDS},
                    "row": one,
                    "hint": "단위가 섞였으면 `convert_unit` 으로 한 단위에 맞추거나(네가 계산하지 "
                    "않는다) 사용자에게 어느 단위로 적을지 묻는다. 출처 · 근거가 정말 다르면 "
                    "같은 항목에 섞지 않는다.",
                }
        row = grouped.setdefault(
            item,
            {
                "item": item,
                "points": [],
                "input_unit": one.get("unit"),
                "scale": one.get("scale"),
                "source": one.get("source"),
                "reference": one.get("reference") or "",
                "note": one.get("note"),
                "secant_reference_k": one.get("secant_reference_k"),
            },
        )
        row["points"].append(
            {
                **{
                    key: one.get(key)
                    for key in declared_points.POINT_CONDITION_KEYS
                    if one.get(key) is not None
                },
                "value": one.get("value"),
            }
        )
    material = await _get(ctx, f"/materials/{material_id}")
    if "error" in material:
        return material
    before = {row.get("item"): row for row in material.get("declared_properties") or []}
    plan = [
        {
            "item": item,
            "points": row["points"],
            "unit": row["input_unit"],
            "source": row["source"],
            "reference": row["reference"],
            "replaces": item in before,
            **(
                {"secant_reference_k": row["secant_reference_k"]}
                if row["secant_reference_k"] is not None
                else {}
            ),
            # **덮어쓰면서 θ₀ 를 안 주면 θ₀ 가 지워진다** — 통째 교체다. 덱의 ZERO · REFT · TREF 가
            # 비게 되니 사람이 먼저 알아야 한다.
            **(
                {
                    "secant_reference_warning": (
                        f"지금 적힌 θ₀ {before[item]['secant_reference_k']:g} K 가 지워집니다 — "
                        "남기려면 secant_reference_k 를 함께 주세요."
                    )
                }
                if item in before
                and before[item].get("secant_reference_k") is not None
                and row["secant_reference_k"] is None
                else {}
            ),
            # 승인된 값을 덮어쓰면 승인이 풀린다(ADR 0049) — 사람이 먼저 알아야 한다.
            **(
                {"approval_warning": warning}
                if (warning := declared_points.approval_warning(before.get(item)))
                else {}
            ),
        }
        for item, row in grouped.items()
    ]
    if dry_run:
        return {
            "dry_run": True,
            "material": material.get("record_name"),
            "will_write": plan,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. `replaces` 가 참인 항목은 덮어쓴다.",
        }
    # **선언 물성은 통째 교체다** — 기존 줄을 되보내고 새것을 더한다(`adopt_catalog_values` 와 같다).
    kept = [
        {
            "item": row["item"],
            "points": declared_points.resent_points(row.get("points", [])),
            "input_unit": row.get("input_unit"),
            "scale": row.get("scale"),
            "source": row.get("source"),
            "reference": row.get("reference"),
            "note": row.get("note"),
            # **되보낼 때 빠뜨리면 θ₀ 가 지워지고 승인이 풀린다** — 통째 교체다.
            "secant_reference_k": row.get("secant_reference_k"),
        }
        for row in material.get("declared_properties", [])
        if row.get("item") not in grouped
    ]
    done = await _send(
        ctx,
        "PATCH",
        f"/materials/{material_id}",
        {"declared_properties": kept + list(grouped.values())},
    )
    if "error" in done:
        return done
    return {"ok": True, "material": done.get("record_name"), "written": plan}


# ── 보강 (점검에서 드러난 누락) ───────────────────────────────────────────────


@mcp.tool()
async def list_card_blocks(ctx: Context) -> dict[str, Any]:
    """**카드가 담을 수 있는 물성 갈래** — 「점탄성은 어디에 사나」 의 답이 여기다.

    카드는 블록의 묶음이다. 어떤 블록이 있는지 모르면 카드를 하나씩 열어 보는
    수밖에 없고, 그러면 **찾는 것이 없다는 사실조차 확인이 안 된다.**

    실측(2026-09-10): 「점탄성 마스터커브나 Prony 적합이 있나」 를 물은 AI 가
    이 도구가 없을 때 **37번** 불렀다 — 검색어를 바꿔 가며 훑고, 카드 40장을 받아
    여섯 장을 열어 보고서야 `viscoelastic` 블록에 닿았다. 이 도구를 두고 다시
    물으니 **16번**이었고, 그 블록을 단 카드를 여섯 장이 아니라 **열 장 다** 찾았다.

    ## 읽는 법

        key         `list_cards`·`get_card` 의 `blocks` 에 그대로 뜨는 이름
        help        이 블록이 무엇인가 — **유효 범위가 여기 적혀 있다**
        in_deck     이 블록이 해석 덱에 실리나. 거짓이면 카드에만 남는다
        produces    그 블록이 든 스칼라(이름·SI 단위)
        rows        표가 있으면 그 열. 비어 있으면 표가 없는 블록이다

    각 항목의 긴 설명까지는 안 싣는다 — 필요하면 `get_card` 로 실물을 봐라.

    **문헌 쪽은 블록이 아니다.** 같은 물성이라도 문헌 카탈로그에서는 파라미터
    벌로 산다(`get_catalog_parameter_sets`). 사내 카드에 없다고 문헌에도 없다고
    답하지 마라.
    """
    got = await _get(ctx, "/fitting/blocks")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    return {
        "count": len(rows),
        "blocks": [
            {
                "key": one.get("key"),
                "label": one.get("label"),
                "help": one.get("help"),
                "in_deck": one.get("in_deck"),
                "produces": [_named(item) for item in one.get("produces") or []],
                "rows": [_named(item) for item in one.get("rows") or []],
            }
            for one in rows
        ],
        "note": "이 이름이 `list_cards`·`get_card` 의 `blocks` 에 그대로 뜬다.",
    }


@mcp.tool()
async def list_cards(
    ctx: Context,
    material_id: str | None = None,
    status: str | None = None,
    limit: int = 20,
    q: str | None = None,
    asked: bool = False,
    test_type: str | None = None,
    owner: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """물성 카드 목록 — 재료를 안 거치고 카드를 찾는다. `q` 는 이름 · 카드 번호 · 재료 번호.
    `asked=True` 면 확정 요청이 와 있는 초안만.

    `status` 는 `published`(확정) · `draft`(초안) · `deprecated`(중지). **확정된
    카드만 해석에 쓴다** — 초안은 만들어 본 것이지 결론이 아니다.

    `test_type` 은 시험 종류 key(`none` 이면 시험 없이 만든 카드), `owner` 는 재료의 소속 부서
    id(`none` 이면 부서 없는 재료). 한 번에 50장까지 — 더 있으면 `next_offset` 을 `offset` 으로.

    `available_formats` 로 그 카드가 지금 낼 수 있는 덱 형식을 알 수 있다.
    """
    start = max(0, offset)
    got = await _get(
        ctx,
        "/fitting/cards",
        {
            "material_id": material_id,
            "status": status,
            "q": q,
            "test_type_key": test_type,
            "owner": owner,
            "asked": "true" if asked else None,
            "limit": max(1, min(limit, MAX_LIMIT)),
            # 0 이면 안 보낸다 — 서버 기본과 같다.
            "offset": start or None,
        },
    )
    if "error" in got:
        return got
    items = got.get("items", [])
    out: dict[str, Any] = {
        "total": got.get("total", 0),
        "cards": [_card_summary(one) | {"material": one.get("material_name")}
                  for one in items],
    }
    return _paged(out, start=start, shown=len(items), total=got.get("total"))


@mcp.tool()
async def add_catalog_property(
    ctx: Context,
    name: str,
    domain: str,
    slug: str,
    si_unit: str,
    symbol: str | None = None,
    test_standard: str | None = None,
    description: str | None = None,
    condition_axes: list[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """문헌 카탈로그에 **없는 물성을 만든다.** 키는 서버가 `local.<domain>.<slug>` 로 짓는다.

    **먼저 `resolve_property(name)` 로 이미 있는지 본다.** 이름·별칭이 같은 물성이
    있으면 서버가 그 키를 알려 주며 거절한다(409) — 같은 물성이 두 키로 살면 값
    검색이 반씩 갈린다. 비슷한 이름이 나오면 사람에게 같은 것인지 묻는다.

    - `domain`: mechanical · thermal · physical · electrical · magnetic · optical ·
      chemical · acoustic · rheological · surface · interface · structure
    - `slug`: 영문 snake_case — `flexural_modulus_wet`. **한 번 만들면 못 바꾼다.**
    - `si_unit`: SI 정본 — `Pa` · `W/(m.K)` · `J/(kg.K)` · 무차원이면 `1`. 값은 이
      단위로 환산돼 저장된다. 경도 같은 눈금은 그 기호(`HV` · `ShoreA` · `IRHD`) — 환산 없음.
    - `condition_axes`: 조건 없이는 무의미한 축 — `["temperature_k"]`.

    시스템 관리자만 만들 수 있다. 만든 뒤 `add_catalog_value` 로 값을 단다.
    사람에게는 `name` 으로 말한다 — 키는 시스템끼리 쓰는 이름표다.

    **기본이 미리보기(dry_run=True)다**(2026-09-30) — 사내 물성을 들이는 다른 걸음(항목 ·
    연결 · 항목란 · 값)과 같다. 키의 slug 는 못 바꾸므로, 지어질 키를 보여 주고 확인받는다.
    """
    body: dict[str, Any] = {
        "name": name,
        "domain": domain,
        "slug": slug,
        "si_unit": si_unit,
        "symbol": symbol,
        "test_standard": test_standard,
        "description": description,
        "condition_axes": condition_axes,
        "value_type": "numeric",
    }
    if dry_run:
        # **만들 때와 같은 검사를 서버에서**(2026-10-20). 전에는 입력을 그대로 돌려줘서 미리보기는
        # 통과하고 실제 생성에서 「단위표에 없습니다」 로 거절되는 일이 있었다(사용자 보고).
        checked = await _send(ctx, "POST", "/catalog/properties/preview", body)
        if "error" in checked:
            return checked
        return {
            "dry_run": True,
            "will_create": checked,
            "note": "만들 때와 같은 검사를 지났습니다. 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 "
            "부르세요. slug 는 한 번 만들면 못 바꿉니다 — resolve_property 로 같은 물성이 없는지 "
            "먼저 봤는지 확인하세요.",
        }
    got = await _send(ctx, "POST", "/catalog/properties", body)
    if "error" in got:
        return got
    return {
        **got,
        "note": (
            f"만들었습니다: {got.get('key')}. 이제 add_catalog_value 로 값을 달거나, "
            "「온톨로지 편집」 의 물성 매핑에서 사내 항목에 이을 수 있습니다."
        ),
    }


@mcp.tool()
async def add_catalog_material(
    ctx: Context,
    name: str,
    category: str,
    manufacturer: str | None = None,
    grade: str | None = None,
    material_code: str | None = None,
    material_class: str | None = None,
    description: str | None = None,
    subsystem: str | None = None,
    attributes: dict[str, Any] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """문헌 카탈로그에 **재료를 만든다** — 문헌상의 등급·제품이지 사내 lot 이 아니다.

    **먼저 `search_catalog(query=이름)` 로 이미 있는지 본다.** 같은 이름이 있으면 서버가 그
    id 를 알려 주며 거절한다(409) — 그 재료에 값을 더한다.

    - `category`: metal · polymer · ceramic · composite · foam · rubber · molecular

    사내 재료를 만들려는 것이면 이 도구가 아니다(`create_material`). 기본은 미리보기 —
    `similar` 를 보고 `dry_run=False`(만든 재료는 MCP 로 못 지운다). `attributes`:
    designation · product_form · condition · thickness_mm · formula · external_ids.
    """
    body = {
        "name": name,
        "category": category,
        "manufacturer": manufacturer,
        "grade": grade,
        "material_code": material_code,
        "material_class": material_class,
        "description": description,
        "subsystem": subsystem,
        "attributes": attributes,
    }
    if dry_run:
        shown = await _send(ctx, "POST", "/catalog/materials/preview", body)
        if "error" in shown:
            return shown
        return {
            "dry_run": True,
            **shown,
            "note": "비슷한 재료가 같은 것이면 그 재료에 값을 다세요. 아니면 dry_run=False.",
        }
    got = await _send(ctx, "POST", "/catalog/materials", body)
    if "error" in got:
        return got
    return {**got, "note": "만들었습니다. add_catalog_value 로 값을 다세요."}


@mcp.tool()
async def add_catalog_value(
    ctx: Context,
    catalog_material_id: str,
    property_key: str,
    value: float,
    unit: str,
    quality_tier: int,
    source_kind: str,
    source_title: str | None = None,
    source_year: int | None = None,
    source_doi: str | None = None,
    source_url: str | None = None,
    source_authors: str | None = None,
    source_detail: str | None = None,
    source_license: str | None = None,
    source_attribution: str | None = None,
    method: str = "handbook",
    conditions: dict[str, Any] | None = None,
    uncertainty: float | None = None,
    notes: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """문헌에서 찾은 값 하나를 **카탈로그 재료에 단다.** 값·단위·조건·방법·등급·출처가
    한 몸이다 — 하나라도 빠지면 그 숫자는 나중에 아무도 못 믿는다.

    **기본이 미리보기(dry_run=True)다.** 무엇이 어디에 어떤 단위로 들어갈지 보이고,
    사람이 확인한 뒤 `dry_run=False` 로 다시 부른다. 값은 **정의의 단위로 환산돼**
    저장된다 — `310 MPa` 로 넣으면 `3.1e8 Pa` 가 된다. 차원이 다르면 거절.

    - `property_key`: `resolve_property` 로 찾은 키. 없는 물성이면 먼저
      `add_catalog_property`.
    - `quality_tier`: 1 그 제품 문서에 인쇄된 실측 · 2 핸드북·규격·공인 DB ·
      3 계열 대표값·2차 인용 · **4 계산·추정·가정**(근거 없는 값).
    - `method`: measured · handbook · digitized(그래프 판독) · computed · estimated.
      computed·estimated 는 tier 4 여야 한다.
    - **출처는 필수** — `source_title`·`source_doi`·`source_url` 중 하나는 있어야 한다.
      `source_kind`: journal · book · database · datasheet · standard · web · other.
      같은 DOI 나 같은 제목+연도의 출처가 이미 있으면 그것에 붙는다.
    - `conditions`: `{"temperature_k": 296.15, "state": "solid"}` 처럼 잰 조건.
      조건 없이 무의미한 물성(온도 의존)은 조건을 꼭 적는다.
    - `source_detail`: 출처 안의 위치 — "표 3", "p. 214", "Fig. 5".

    **찾은 값을 그대로 옮기지 말고, 출처에 적힌 단위와 조건을 같이 옮긴다.** 웹에서
    본 숫자를 출처 없이 넣지 않는다 — 출처를 못 대면 넣지 않는 것이 맞다.
    """
    body: dict[str, Any] = {
        "property_key": property_key,
        "value_num": value,
        "unit": unit,
        "method": method,
        "quality_tier": quality_tier,
        "conditions": conditions,
        "uncertainty": uncertainty,
        "source": {
            "kind": source_kind,
            "title": source_title,
            "year": source_year,
            "doi": source_doi,
            "url": source_url,
            "authors": source_authors,
            "license": source_license,
            "attribution": source_attribution,
        },
        "source_detail": source_detail,
        "notes": notes,
    }
    if dry_run:
        material = await _get(ctx, f"/catalog/materials/{catalog_material_id}")
        if "error" in material:
            return material
        # **넣을 때와 같은 검사를 서버에서**(2026-10-20) — 단위 환산 · 눈금 일치 · 출처 · 등급.
        # 전에는 키와 출처만 보고 「환산해 저장」 이라 말해, 눈금이 다른 값도 미리보기를 통과했다.
        checked = await _send(
            ctx, "POST", f"/catalog/materials/{catalog_material_id}/values/preview", body
        )
        if "error" in checked:
            return checked
        stored = f"{checked.get('value_num')} {checked.get('unit') or ''}".strip()
        return {
            "dry_run": True,
            "material": material.get("name"),
            "property": checked.get("property_name"),
            "will_store": stored
            + (f" ({checked['converted']})" if checked.get("converted") else ""),
            "quality_tier": quality_tier,
            "method": method,
            "conditions": conditions,
            "source": body["source"],
            **_warned(checked),
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    got = await _send(ctx, "POST", f"/catalog/materials/{catalog_material_id}/values", body)
    if "error" in got:
        return got
    stored = _catalog_value(got.get("value") or {})
    return {
        "stored": stored,
        "value_id": (got.get("value") or {}).get("id"),
        **({"converted": got["converted"]} if got.get("converted") else {}),
        **_warned(got),
        "note": "넣었습니다. 잘못 넣었으면 delete_catalog_value 로 지웁니다(넣은 사람·관리자만).",
    }


@mcp.tool()
async def deprecate_catalog_property(
    ctx: Context,
    property_key: str,
    superseded_by: str | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """물성 키를 **폐기한다 — 지우지 않는다.** 값·매핑이 걸렸거나 사전이 이미 나간 키를
    물리는 길이다(관리자만).

    폐기되면 새 값을 못 달고, 채우기에서 빠지고, `resolve_property` 에서 뒤로 밀리며
    후속 키를 함께 말한다. `superseded_by` 는 살아 있는 키여야 한다 — 폐기된 키를 후속으로
    못 둔다. 후속 없이 폐기하면 그 물성에 새 값을 달 곳이 없다는 뜻이다.

    **기본이 미리보기** — 사람에게 보이고 확인받은 뒤 `dry_run=False`. 폐기는 되돌릴 수
    있지만, 사전을 받아 간 시스템은 그 사이에 옮겨 갔을 수 있다.
    """
    if dry_run:
        return {
            "dry_run": True,
            "will_deprecate": property_key,
            "superseded_by": superseded_by,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. "
            + ("" if superseded_by else "후속 키가 없다 — 그 물성에 새 값을 달 곳이 없어진다."),
        }
    got = await _send(
        ctx,
        "POST",
        f"/catalog/properties/{property_key}/deprecate",
        {"superseded_by": superseded_by, "note": note},
    )
    if "error" in got:
        return got
    return {
        **got,
        "note": (
            f"폐기했습니다: {property_key}"
            + (f" → 대신 {superseded_by}" if superseded_by else " (후속 없음)")
            + ". 되돌리려면 화면의 물성 매핑에서 「폐기 취소」."
        ),
    }


@mcp.tool()
async def migrate_catalog_property(
    ctx: Context, property_key: str, to: str | None = None, dry_run: bool = True
) -> dict[str, Any]:
    """폐기된 키에 걸린 값·사내 매핑·별칭을 **후속 키로 옮긴다**(관리자만).

    **기본이 미리보기(dry_run=True)다** — 몇 건이 옮겨지고 몇 건이 남는지 사람에게 보이고
    확인받은 뒤 `dry_run=False` 로 다시 부른다. 자동으로 옮기지 않는 이유: 값은 출처·조건과
    한 몸이라 「같은 물성」 이라는 판단은 사람이 한다.

    - 옮기는 값은 **MatNexus 에서 직접 넣은 것만.** 이관해 온 값(`values_imported`)은
      원본(MaterialTwin)이 정본이라 못 옮긴다.
    - 두 키의 단위가 다르면 같은 차원일 때만 환산한다(`converted`). 차원이 다르면 거절.
    - `to` 를 비우면 폐기 때 적어 둔 후속 키.
    """
    got = await _send(
        ctx, "POST", f"/catalog/properties/{property_key}/migrate", {"to": to, "dry_run": dry_run}
    )
    if "error" in got:
        return got
    if dry_run:
        return {
            **got,
            "note": (
                f"직접 넣은 값 {got.get('values')}건 · 매핑 {got.get('links')}건 · 별칭 "
                f"{got.get('aliases')}건을 {got.get('to_key')} 로 옮깁니다"
                + (
                    f" — 이관해 온 값 {got['values_imported']}건은 못 옮깁니다."
                    if got.get("values_imported")
                    else "."
                )
                + " 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
            ),
        }
    return {**got, "note": "옮겼습니다."}


@mcp.tool()
async def delete_catalog_value(
    ctx: Context, value_id: str, dry_run: bool = True
) -> dict[str, Any]:
    """직접 넣은 문헌 값 하나를 지운다 — 넣은 사람이거나 관리자만. 이관해 온 값은
    원본(MaterialTwin)이 정본이라 못 지운다. **되돌릴 수 없다** — 기본이 미리보기이고, 지울 값을
    사람에게 보이고 확인받은 뒤 `dry_run=False`."""
    if dry_run:
        return {
            "dry_run": True,
            "will_delete": value_id,
            "note": "되돌릴 수 없다 — 어느 재료의 무슨 값인지(get_catalog_material) 사람에게 보이고 "
            "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    got = await _send(ctx, "DELETE", f"/catalog/values/{value_id}")
    if "error" in got:
        return got
    return {"ok": True, "deleted": value_id}


@mcp.tool()
async def add_catalog_series(
    ctx: Context,
    catalog_material_id: str,
    kind: str,
    label: str,
    quality_tier: int,
    source_kind: str,
    source_title: str | None = None,
    source_year: int | None = None,
    source_doi: str | None = None,
    source_url: str | None = None,
    source_detail: str | None = None,
    source_license: str | None = None,
    source_attribution: str | None = None,
    method: str = "handbook",
    x_key: str | None = None,
    x_unit: str | None = None,
    columns: list[dict[str, Any]] | None = None,
    rows: list[list[float | None]] | None = None,
    row_conditions: list[dict[str, Any]] | None = None,
    model: str | None = None,
    property_key: str | None = None,
    terms: list[dict[str, Any]] | None = None,
    conditions: dict[str, Any] | None = None,
    notes: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """**이어진 값 한 벌**(곡선 · 표 · 계수 묶음)을 한 번에 카탈로그 재료에 단다 — 점마다
    `add_catalog_value` 와 같은 검사. 출처 · 등급 · 방법은 벌 전체가 하나다. 기본은 미리보기.

    - `kind="curve"`: `x_key` 는 정의의 조건축(`temperature_k` · `strain_pct` …),
      `x_unit` 은 축 값 단위(°C 면 K 로 바꿔 저장). `columns=[{"property_key", "unit"}]`,
      `rows=[[x, y1, …], …]`(빈 칸 null). 점 2개 이상, 같은 x 는 한 번.
    - `kind="scatter"`: S-N 처럼 같은 x 가 여럿. `row_conditions` 로 줄마다 `runout`.
    - `kind="parameter_set"`: `model`(anand · prony) · `property_key` ·
      `terms=[{"term", "value", "unit", "property_key"?}]`. 무차원 키의 항은 단위 그대로.

    값을 낱개로 수십 번 넣지 말고 이것으로 넣는다 — 한 곡선이라는 사실이 남는다.
    """
    body: dict[str, Any] = {
        "kind": kind,
        "label": label,
        "x_key": x_key,
        "x_unit": x_unit,
        "columns": columns or [],
        "rows": rows or [],
        "row_conditions": row_conditions,
        "model": model,
        "property_key": property_key,
        "terms": terms or [],
        "conditions": conditions,
        "method": method,
        "quality_tier": quality_tier,
        "source": {
            "kind": source_kind,
            "title": source_title,
            "year": source_year,
            "doi": source_doi,
            "url": source_url,
            "license": source_license,
            "attribution": source_attribution,
        },
        "source_detail": source_detail,
        "notes": notes,
    }
    if dry_run:
        shown = await _send(
            ctx, "POST", f"/catalog/materials/{catalog_material_id}/series/preview", body
        )
        if "error" in shown:
            return shown
        return {
            "dry_run": True,
            "series": shown.get("series"),
            "points": (shown.get("points") or [])[:12],
            "point_count": len(shown.get("points") or []),
            "converted": shown.get("converted"),
            **_warned(shown),
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    got = await _send(ctx, "POST", f"/catalog/materials/{catalog_material_id}/series", body)
    if "error" in got:
        return got
    series = got.get("series") or {}
    return {
        "series_id": series.get("id"),
        "point_count": series.get("point_count"),
        "converted": got.get("converted"),
        **_warned(got),
        "note": "넣었습니다. 잘못 넣었으면 delete_catalog_series 로 점과 함께 지웁니다.",
    }


@mcp.tool()
async def delete_catalog_series(
    ctx: Context, series_id: str, dry_run: bool = True
) -> dict[str, Any]:
    """직접 넣은 이어진 값 한 벌을 점과 함께 지운다 — 넣은 사람이거나 관리자만. **되돌릴 수
    없다** — 기본이 미리보기이고, 사람에게 보이고 확인받은 뒤 `dry_run=False`."""
    if dry_run:
        points = await _get(ctx, f"/catalog/series/{series_id}/points")
        if isinstance(points, dict) and "error" in points:
            return points
        # 응답은 `{series, points}` 다 — 전에는 없는 `items` 를 세어 늘 「점 0개」 였다(2026-11-28).
        count = len(points) if isinstance(points, list) else len((points or {}).get("points", []))
        return {
            "dry_run": True,
            "will_delete": series_id,
            "points": count,
            "note": f"되돌릴 수 없다 — 점 {count}개가 함께 지워진다. 사람에게 보이고 확인받은 뒤 "
            "dry_run=False 로 다시 부르세요.",
        }
    got = await _send(ctx, "DELETE", f"/catalog/series/{series_id}")
    if "error" in got:
        return got
    return {"ok": True, "deleted": series_id}


#: 반입 묶음 파일의 상한 — 이보다 크면 묶음을 나눈다(한 요청 · 한 트랜잭션).
BATCH_FILE_MAX = 20 * 1024 * 1024


@mcp.tool()
async def import_catalog_batch(ctx: Context, path: str, dry_run: bool = True) -> dict[str, Any]:
    """**반입 묶음 파일**(JSON, `path`)을 문헌 카탈로그에 한 번에 들인다(자료 관리자, ADR 0068).

    전부 되거나 전부 안 되고, 같은 외부 키 · 내용은 그대로 둔다(다시 불러도 안전). 기본은
    미리보기 — `problems` 가 비면 `dry_run=False`. 값을 낱개로 수백 번 넣지 않는다.
    """
    file = _file_arg(path, what="묶음 파일")
    if isinstance(file, dict):
        return file
    if file.suffix.lower() != ".json":
        return {"error": f"묶음 파일(.json)이 아닙니다: {path}"}
    if file.stat().st_size > BATCH_FILE_MAX:
        return {"error": "묶음 파일이 20 MB 를 넘습니다 — 묶음을 나누세요."}
    try:
        bundle = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"error": f"묶음 파일을 읽지 못했습니다: {exc}"}
    query = "true" if dry_run else "false"
    got = await _send(ctx, "POST", f"/catalog/batches/import?dry_run={query}", bundle)
    if "error" in got:
        return got
    problems = got.get("problems") or []
    return {
        **{key: got.get(key) for key in ("batch_key", "dry_run", "applied", "points", "licenses")},
        "counts": {
            kind: got.get(kind) for kind in ("sources", "materials", "values", "series")
        },
        # 있던 재료에 붙는 항목 — 원본 번호가 하나 어긋나면 이웃 재료에 붙으니 이름을 대 본다.
        "attached": got.get("attached") or [],
        # 막지 않는 경고 — 문헌 조건 칸 목록 밖의 조건 칸 이름(GET /catalog/condition-fields).
        "warnings": (got.get("warnings") or [])[:20],
        "problems": problems[:30],
        **({"more_problems": len(problems) - 30} if len(problems) > 30 else {}),
        "note": (
            "미리보기입니다 — 문제가 없으면 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
            if dry_run
            else "들였습니다. get_catalog_batch 로 줄 수 · 라이선스를 확인하세요."
        ),
    }


@mcp.tool()
async def get_catalog_batch(ctx: Context, key: str | None = None) -> dict[str, Any]:
    """반입 묶음 하나(또는 `key` 없이 목록) — 줄 수 · 라이선스 집계 · 사내가 받아 간 값 수."""
    if key:
        return await _get(ctx, f"/catalog/batches/{key}")
    batches = await _get(ctx, "/catalog/batches")
    if isinstance(batches, dict) and "error" in batches:
        return batches  # 못 읽었다 — `{"batches": {"error": …}}` 로 감싸면 목록처럼 읽힌다(2026-11-28)
    return {"batches": batches}


@mcp.tool()
async def compare_catalog_materials(
    ctx: Context, catalog_material_ids: list[str]
) -> dict[str, Any]:
    """문헌 재료 여럿을 **한 표로 견준다**(최대 8종).

    물성마다 재료별 대표값이 한 줄로 오고, 값이 없는 칸은 빈 칸이다 — **빈 칸을
    0 으로 읽지 않는다**(그 재료에 그 물성 데이터가 없다는 뜻이다).

    각 칸의 `quality_tier` 와 `n_candidates`(후보 수)를 함께 본다 — tier 가 다른
    값을 나란히 놓고 「A 가 B 보다 크다」 고 말할 때는 그 사실을 밝힌다.
    """
    if not catalog_material_ids:
        return {"error": "재료 id 를 하나 이상 주세요."}
    if len(catalog_material_ids) > 8:
        # 말없이 자르면 8개만 온 표를 「전부」 로 옮긴다(2026-11-15 전반 점검).
        return {
            "error": f"한 번에 8개까지입니다 — {len(catalog_material_ids)}개를 받았습니다. 나눠 부르세요."
        }
    got = await _get(ctx, "/catalog/compare", {"ids": ",".join(catalog_material_ids[:8])})
    if "error" in got:
        return got
    names = [one.get("name") for one in got.get("materials", [])]
    rows = []
    for row in got.get("rows", []):
        cells = []
        for cell in row.get("cells", []):
            value = cell.get("value_num")
            cells.append(
                None
                if value is None and not cell.get("value_text")
                else {
                    "value": value if value is not None else cell.get("value_text"),
                    "quality_tier": cell.get("quality_tier"),
                    "n_candidates": cell.get("n_candidates"),
                    # 대표값이 재료마다 다른 온도일 수 있다 — 「A 가 B 보다 크다」 가 온도 차이일 수
                    # 있어 조건을 함께 싣는다(2026-11-28 전반 점검).
                    **({"conditions": cell["conditions"]} if cell.get("conditions") else {}),
                }
            )
        rows.append(
            {
                "property": row.get("name"),
                "property_key": row.get("property_key"),
                "unit": row.get("unit"),
                "values": cells,
            }
        )
    return {
        "materials": names,
        "note": "values 의 차례는 materials 차례와 같다. null 은 그 재료에 그 물성이 없다는 뜻이다.",
        "rows": rows,
    }


@mcp.tool()
async def measurement_gaps(ctx: Context) -> dict[str, Any]:
    """**재는 법을 모르는 물성이 무엇인가** — 측정 지식의 빈 칸.

    카탈로그 물성 정의 전수를 훑어, 측정 기법 · 장비 모델이 이어진 것(`covered`)과
    하나도 없는 것(`gaps`)을 가른다. **우리가 그 장비를 가졌는지는 모른다** — 보유
    장비의 정본은 TestScope 다.

    응답이 길어지므로 빈 칸은 값이 많은 순으로 앞쪽만 낸다 — 전부 필요하면
    화면(측정법)에서 본다.
    """
    got = await _get(ctx, "/metrology/coverage")
    if "error" in got:
        return got
    covered = got.get("covered", [])
    gaps = got.get("gaps", [])
    gaps_sorted = sorted(gaps, key=lambda one: -(one.get("value_count") or 0))[:15]
    return {
        "covered_count": len(covered),
        "gap_count": len(gaps),
        "gaps_top": [
            {
                "property": one.get("name"),
                "property_key": one.get("property_key"),
                "domain": one.get("domain"),
                "catalog_value_count": one.get("value_count"),
            }
            for one in gaps_sorted
        ],
        "note": (
            "gaps 는 측정 기법 · 장비 정보가 아예 없는 물성이다. 우리가 그 장비를 가졌는지는"
            " TestScope 가 정본이라 여기서 「못 잰다」 고 하지 않는다."
        ),
    }


@mcp.tool()
async def platform_summary(ctx: Context) -> dict[str, Any]:
    """플랫폼에 **무엇이 얼마나 있나** — 먼저 규모를 알고 시작한다.

    사내 재료·시험·카드, 문헌 카탈로그(재료·값·출처·등급 분포), 측정법(장비·
    보유)을 한 번에 센다.
    """
    catalog = await _get(ctx, "/catalog/summary")
    metrology = await _get(ctx, "/metrology/summary")
    materials = await _get(ctx, "/materials", {"limit": 1})
    runs = await _get(ctx, "/test-runs", {"limit": 1})
    cards = await _get(ctx, "/fitting/cards", {"limit": 1})
    out: dict[str, Any] = {}
    if isinstance(materials, dict) and "error" not in materials:
        out["materials"] = materials.get("total")
    if isinstance(runs, dict) and "error" not in runs:
        out["test_runs"] = runs.get("total")
    if isinstance(cards, dict) and "error" not in cards:
        out["cards"] = cards.get("total")
    if isinstance(catalog, dict) and "error" not in catalog:
        out["catalog"] = {
            "materials": catalog.get("materials"),
            "values": catalog.get("values"),
            "sources": catalog.get("sources"),
            "properties": catalog.get("definitions"),
            "tier_counts": catalog.get("tiers"),
        }
    if isinstance(metrology, dict) and "error" not in metrology:
        out["metrology"] = {
            "instruments_in_catalog": metrology.get("instruments"),
            "instruments_owned": metrology.get("instruments_owned"),
            "properties_covered": metrology.get("properties_covered"),
            "properties_total": metrology.get("properties_total"),
        }
    out["note"] = (
        "카탈로그 tier_counts 의 4 는 추정·가정값 수다 — 그 비중을 사람에게 말할 때"
        " 함께 밝힌다."
    )
    return out

# ── 리소스 (MaterialTwin 에서 — 도구 목록에 상주 비용을 안 얹는다) ─────────────


def max_limit(value: int) -> int:
    """상한을 강제한다. 도구 인자 이름이 `max` 라 내장 함수를 못 쓴다."""
    return MAX_LIMIT if value > MAX_LIMIT else (1 if value < 1 else value)


@mcp.tool()
async def resolve_property(ctx: Context, name: str) -> dict[str, Any]:
    """**물성 이름 → 물성 키.** 값을 묻기 전에 여기부터 거친다.

    사람이 부르는 말과 DB 의 키는 다르다. 한글·영문·기호·규격 표기가 다 들어오고
    (「항복강도」·「yield strength」·「Rp0.2」·「0.2% proof stress」), 비슷한
    이름의 **다른** 물성이 나란히 있다.

    ## 왜 이것부터인가 — 실측(2026-09-08)

        rheological.yield_stress    「항복응력」      9건   8 ~ 20 Pa      ← 유변학
        mechanical.yield_strength   「항복강도」    486건   0.1 ~ 2310 MPa  ← 금속

    이름이 정확히 「항복응력」 인 정의는 **페이스트가 흐르기 시작하는 응력**이다.
    사람이 「항복응력 200MPa」 를 물으면 금속의 항복강도를 뜻하는데, 이름만 맞춰
    고르면 9건짜리 엉뚱한 물성에 답하게 된다.

    ## `ambiguous` 가 참이면 고르지 말고 되물어라

    도메인이 다른 후보가 나란히 섰다는 뜻이다. 그때 하나를 골라 답하면 **조용히
    틀린 답**이 나간다 — 사용자에게 어느 쪽인지 물어라.

    `value_count` 가 0이면 그 물성으로는 아무것도 못 찾는다. `internal_items` 가
    있으면 사내에서 실제로 쓰는 물성이고, `measured_keys` 가 있으면 **시험 처리가
    이 물성을 실제로 잰다**(`proof_stress` 처럼) — 그때 `find_by_property` 는 잰
    값까지 찾는다.

    **사람에게는 `name` 으로 말한다.** `key`(`mechanical.yield_strength`)는 시스템끼리
    쓰는 이름표라 사람 앞에 안 꺼낸다 — 「항복강도」 라고 말한다.

    ## `description` 이 그 물성의 **정의문**이다

    후보를 고를 때 이름보다 이것을 읽어라 — 「항복응력」(페이스트가 흐르기 시작하는 응력)과
    「항복강도」(금속의 0.2 % 내력)는 이름이 아니라 정의문으로 갈린다. 사람이 「그게 뭐냐」 고
    물으면 **지어내지 말고 이 글을 옮긴다.** `test_standard` 는 대표 시험 규격이다. 비어 있으면
    정의문이 아직 없는 것이다 — 그렇다고 말해라.

    **`deprecated` 가 참이면 그 키를 쓰지 않는다** — `superseded_by` 의 키로 값을 묻고
    값을 단다. 폐기된 키는 뒤로 밀려 서므로 첫 후보가 살아 있는 키다.

    ## `parameterized` 가 참이면 **변수를 먼저 골라야 한다**

    한 이름에 변수 여럿이 들어 있다는 뜻이다 — 「Anand 점소성 상수」 하나에
    `A`(1/s)·`h0`(MPa)·`Q/R`(K) 등 9개가 있다. `terms` 에서 고른 것을
    `find_by_property(term=...)` 로 넘긴다. 안 고르고 값을 물으면 서로 다른
    단위의 숫자를 섞어서 답하게 되므로 서버가 거절한다.
    """
    got = await _get(ctx, "/catalog/properties/resolve", {"q": name})
    if "error" in got:
        return got
    if not got.get("candidates"):
        return {
            "query": name,
            "candidates": [],
            "hint": (
                f"'{name}' 로 물성을 찾지 못했습니다. `get_taxonomy` 로 어떤 물성 "
                "도메인이 있는지 보거나, 다른 이름으로 다시 물어보세요. **이 이름은 서버가 "
                "별칭 후보로 남겨 두었습니다** — 관리자가 「온톨로지 편집」 화면에서 어느 물성인지 "
                "이어 주면 다음부터 이 말로 찾힙니다. 사람에게 그렇게 말해라."
            ),
        }
    return got


@mcp.tool()
async def get_property_classification(ctx: Context, field: str | None = None) -> dict[str, Any]:
    """**물성 분류 — 분야 › 물성군 › 물성**(ADR 0054). 「강도 계열 물성이 뭐가 있나」 에 답한다.

    물성(허브 키)은 문헌 + 사내(`local.`) 전부다. 물성 하나는 물성군 하나에, 물성군 하나는
    분야 하나에 든다. 바깥 시스템(Standard Platform)도 이 분류 그대로 물성 목록을 받는다.

    `field` 를 주면 그 분야의 군과 군 안의 물성까지(이름이나 키 — 「기계」 · `mechanical`).
    비우면 분야마다 군 이름과 물성 수만 준다 — 271종을 한 번에 펴면 길다.

    **분류는 키 앞머리와 다를 수 있다** — `mechanical.` 은 식별자의 일부일 뿐이다. 사람에게는
    분야 · 군의 이름으로 말한다. `unclassified` 는 아직 군에 안 든 물성 수다 — 분류를 고치는
    것은 `classify_properties` 다.
    """
    got = await _get(ctx, "/catalog/taxonomy")
    if "error" in got:
        return got
    fields = [one for one in got.get("fields", []) if not one.get("retired")]
    groups = [one for one in got.get("groups", []) if not one.get("retired")]
    properties = got.get("properties", [])
    inside: dict[str, list[dict[str, Any]]] = {}
    for one in properties:
        if one.get("group_key"):
            inside.setdefault(one["group_key"], []).append(one)
    if field:
        wanted = field.strip().casefold()
        hit = next(
            (
                one
                for one in fields
                if wanted in (one["key"].casefold(), one["name"].casefold())
            ),
            None,
        )
        if hit is None:
            return {
                "error": f"'{field}' 분야가 없습니다 — 아래 이름이나 키로 다시 부르세요.",
                "fields": [{"key": one["key"], "name": one["name"]} for one in fields],
            }
        return {
            "field": {"key": hit["key"], "name": hit["name"], "description": hit["description"]},
            "groups": [
                {
                    "key": group["key"],
                    "name": group["name"],
                    "description": group["description"],
                    "properties": [
                        {
                            "key": one["key"],
                            "name": one["name"],
                            "unit": one["si_unit"],
                            "deprecated": one["deprecated"],
                        }
                        for one in inside.get(group["key"], [])
                    ],
                }
                for group in groups
                if group["field_key"] == hit["key"]
            ],
        }
    return {
        "fields": [
            {
                "key": one["key"],
                "name": one["name"],
                "property_count": one["property_count"],
                "groups": [
                    {
                        "key": group["key"],
                        "name": group["name"],
                        "property_count": group["property_count"],
                    }
                    for group in groups
                    if group["field_key"] == one["key"]
                ],
            }
            for one in fields
        ],
        "total": len(properties),
        "unclassified": sum(1 for one in properties if not one.get("group_key")),
        "note": "군 안의 물성까지 보려면 field 를 주고 다시 부르세요.",
    }


#: 밀어 넣기 미리보기에서 종류마다 싣는 줄 수 — 271종을 다 실으면 대화가 그것으로 찬다.
_PLAN_ITEMS = 60


@mcp.tool()
async def classify_properties(
    ctx: Context, rows: list[dict[str, str]], dry_run: bool = True
) -> dict[str, Any]:
    """★ 물성 분류를 밀어 넣는다 — 줄마다 분야 › 물성군 › 물성. **기본이 미리보기다.**

        rows = [{"field": "기계", "group": "강도", "property": "mechanical.yield_strength"}, …]

        field · group   이름이나 키. 없는 분야 · 군은 만든다(키는 서버가 지어 준다)
        property        **키를 적어라.** 이름도 받지만 정확히 하나에 맞아야 하고, 이름이 같은
                        다른 물성이 있다 — 「항복응력」 은 유변학 물성이다. `resolve_property`
                        로 키를 먼저 찾는다. 비우면 그 줄은 분야 · 군만 만든다
        field_key · group_key · field_description · group_description   (선택)

    미리보기의 `errors` 가 하나라도 있으면 **하나도 안 들어간다.** `cross_domain` 에 실린
    물성은 키 앞머리와 다른 분야로 가는 것 — 사람에게 맞는지 묻는다. 다른 군에 있던 물성은
    옮겨진다(물성은 한 군에만 든다). 사람이 「그대로」 라고 하면 `dry_run=False` 로 다시 부른다.
    **자료 관리자의 토큰이어야** 한다 — 아니면 서버가 거절한다.
    """
    if not rows:
        return {"error": "rows 가 비었습니다 — 줄마다 field · group · property 를 적으세요."}
    got = await _send(
        ctx, "POST", "/catalog/taxonomy/import", {"rows": rows, "dry_run": dry_run}
    )
    if not isinstance(got, dict) or "error" in got:
        return got

    def changed(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [one for one in items if one.get("action") != "unchanged"]

    members = got.get("members", [])
    out: dict[str, Any] = {
        "applied": got.get("applied"),
        "errors": got.get("errors", []),
        "counts": {
            kind: {
                action: sum(1 for one in got.get(kind, []) if one.get("action") == action)
                for action in ("create", "update", "move", "restore", "assign", "unchanged")
                if any(one.get("action") == action for one in got.get(kind, []))
            }
            for kind in ("fields", "groups", "members")
        },
        "fields": changed(got.get("fields", []))[:_PLAN_ITEMS],
        "groups": changed(got.get("groups", []))[:_PLAN_ITEMS],
        "members": changed(members)[:_PLAN_ITEMS],
        "cross_domain": [
            {
                "property_key": one["property_key"],
                "property_name": one["property_name"],
                "domain": one.get("domain"),
                "group_key": one["group_key"],
            }
            for one in changed(members)
            if one.get("cross_domain")
        ],
    }
    if dry_run:
        out["note"] = (
            "미리보기다 — 아무것도 안 바뀌었다. 새로 생기는 분야 · 군과 cross_domain 을 사람에게"
            " 보이고, 「그대로」 라고 하면 dry_run=False 로 다시 부른다. errors 가 있으면 안 들어간다."
        )
    return out


# ── Standard Platform 코어 온톨로지(ADR 0063, 2026-10-21) ──────────────────────
#
# SP 의 코어(부서 · 기관 · 장비 · PLM · 물성 …)를 받아 둔 것을 보고, MatNexus 의 기준정보 값 ·
# 물성 · 분류와 **잇는다.** 어느 타입이 어느 축인지 코드가 정하지 않는다 — 운영 데이터를 보며
# 사람이 정한다. 그래서 대조는 후보만 내고, 잇기는 미리보기를 사람에게 보인 뒤에 한다.

_SP_TYPE_KEYS = (
    "slug",
    "label",
    "published",
    "sp_count",
    "received",
    "deleted",
    "relations",
    "links",
    "rows_as_of",
)
_SP_RUN_KEYS = ("trigger", "full", "ok", "error", "warnings", "revision", "started_at", "finished_at")


@mcp.tool()
async def sp_core_status(ctx: Context) -> dict[str, Any]:
    """SP(Standard Platform) 코어 온톨로지를 **무엇까지 받아 두었나** — 타입마다 받은 수 ·
    칸 · 연결 수, 최근 받기의 오류 · 경고, 설정. 잇기 전에 먼저 본다(`get_guide` 의 「SP 코어」)."""
    got = await _get(ctx, "/sp-core/status")
    if not isinstance(got, dict) or "error" in got:
        return got
    return {
        "configured": got.get("configured"),
        "source": got.get("source"),
        "links": got.get("links"),
        "types": [
            {
                **{key: one.get(key) for key in _SP_TYPE_KEYS},
                "properties": [p.get("key") for p in one.get("properties") or []],
            }
            for one in got.get("types", [])
        ],
        "runs": [{key: one.get(key) for key in _SP_RUN_KEYS} for one in got.get("runs", [])[:3]],
    }


@mcp.tool()
async def find_sp_core_objects(
    ctx: Context,
    type: str | None = None,
    q: str | None = None,
    key: str | None = None,
    include_deleted: bool = False,
    limit: int = 30,
    offset: int = 0,
) -> dict[str, Any]:
    """받은 SP 코어 객체를 찾는다 — `type`(slug) · `q`(이름 · key 의 글자). `type` 과 `key` 를
    함께 주면 그 하나를 선(관계) · 연결과 함께 준다. 더 있으면 `next_offset` 을 `offset` 으로."""
    if key:
        if not type:
            return {"error": "key 를 주면 type(SP 타입 slug)도 주세요."}
        return await _get(ctx, f"/sp-core/objects/{quote(type, safe='')}/{quote(key, safe='')}")
    start = max(0, offset)
    got = await _get(
        ctx,
        "/sp-core/objects",
        {
            "type": type,
            "q": q,
            "include_deleted": include_deleted,
            "limit": min(max(limit, 1), 200),
            # 0 이면 안 보낸다 — 전과 같은 요청이다(VOC 42).
            "offset": start or None,
        },
    )
    # 다른 목록 도구와 같이 `complete` · `next_offset` 을 단다(2026-11-14 검토).
    if isinstance(got, dict) and "error" not in got:
        return _paged(got, start=start, shown=len(got.get("items") or []), total=got.get("total"))
    return got


@mcp.tool()
async def match_sp_core(
    ctx: Context, sp_type: str, target: str, vocabulary: str | None = None
) -> dict[str, Any]:
    """SP 타입 하나를 MatNexus 대상 하나와 **대조**한다 — 쓰지 않는다. `target`: term(기준정보 값,
    `vocabulary` 에 축 slug) · property · property_group · property_field. `matched` 는 key · 이름 ·
    별칭이 하나에만 맞은 후보, `ambiguous` 는 둘 이상. **후보도 사람에게 확인받은 뒤 잇는다.**"""
    return await _get(
        ctx, "/sp-core/match", {"sp_type": sp_type, "target": target, "vocabulary": vocabulary}
    )


@mcp.tool()
async def link_sp_core(
    ctx: Context, items: list[dict[str, str]], note: str | None = None, dry_run: bool = True
) -> dict[str, Any]:
    """★ SP 객체를 MatNexus 대상에 잇는다 — `items` = [{sp_type, sp_key, target, target_ref}]
    (`match_sp_core` 가 준 그대로). 기본이 미리보기, 오류가 한 줄이라도 있으면 하나도 안 잇는다.
    연결은 기록일 뿐 값은 안 바뀐다. 자료 관리자의 토큰이어야 한다."""
    if not items:
        return {"error": "items 가 비었습니다."}
    return await _send(
        ctx, "POST", "/sp-core/links", {"items": items, "note": note, "dry_run": dry_run}
    )


@mcp.tool()
async def unlink_sp_core(
    ctx: Context, link_ids: list[str], dry_run: bool = True
) -> dict[str, Any]:
    """★ 연결을 끊는다 — `link_ids` 는 `match_sp_core` · `find_sp_core_objects` 가 준 연결 id.
    기본이 미리보기. 자료 관리자."""
    if not link_ids:
        return {"error": "link_ids 가 비었습니다."}
    return await _send(
        ctx, "POST", "/sp-core/links/remove", {"ids": link_ids, "dry_run": dry_run}
    )


@mcp.tool()
async def sync_sp_core(ctx: Context, full: bool = False, dry_run: bool = True) -> dict[str, Any]:
    """★ SP 코어 받기를 지금 부른다(보통 하루 한 번 저절로) — 워커가 돌고, 결과는
    `sp_core_status` 의 runs. `full` 이면 처음부터 받아 SP 에서 빠진 것을 사라진 것으로 둔다.
    기본이 미리보기. 자료 관리자."""
    if dry_run:
        status = await _get(ctx, "/sp-core/status")
        if not isinstance(status, dict) or "error" in status:
            return status
        runs = status.get("runs") or []
        return {
            "dry_run": True,
            "configured": status.get("configured"),
            "source": status.get("source"),
            "last_run": {key: runs[0].get(key) for key in _SP_RUN_KEYS} if runs else None,
            "will": f"받기를 큐에 넣는다(full={full}) — 워커가 돈다",
            "note": "사람에게 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    return await _send(ctx, "POST", "/sp-core/sync", {"full": full})


def _criterion_value(one: dict[str, Any] | None) -> dict[str, Any] | None:
    """허용치 값 하나 — 출처 · 등급 · 주의만 남긴다(줄이 백 개면 대화가 그것으로 찬다)."""
    if not one:
        return None
    source = one.get("source") or {}
    return {
        "value_si": one.get("value_si"),
        "tier": one.get("quality_tier"),
        "source": " · ".join(
            str(part) for part in (source.get("title"), source.get("year"), source.get("doi")) if part
        )
        or None,
        "value_id": one.get("value_id"),
        **({"caveat": one["caveat"]} if one.get("caveat") else {}),
    }


@mcp.tool()
async def get_criteria(
    ctx: Context,
    catalog_material_ids: list[str] | None = None,
    query: str | None = None,
    material: str | None = None,
    failure_mode: str | None = None,
    metric: str | None = None,
    property_keys: list[str] | None = None,
    test_method: str | None = None,
    max_tier: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """**허용치** — 문헌 값을 재질 · 고장모드 · 지표 · 시험법으로 묶어 줄마다 대표 · 하한 · 상한.

    재질은 문헌 재료 id(`catalog_material_ids`) · 이름(`query`) · 사내 재료(`material`, 이어진 문헌
    재료로) 중 하나. 재질 없이 부르면 고장모드 · 지표 어휘(`modes`)만 준다.

        failure_mode   yield · ultimate · fracture_strain · fatigue · toughness · adhesion · impact
        metric         stress · strain · stress_intensity · line_force · energy · energy_per_area

    한 줄은 한 재료 · 물성 · 조건(온도 · 방향 · 시험규격)이다 — 평균하지 않는다. `value_si` 는 줄의
    `si_unit` 으로 읽는다. `representative` 가 비고 `caveat` 이 서면 범위의 끝만 있다 — 하한을 대표처럼
    옮기지 마라. tier 4 는 추정이다. 문헌만이다(사내 시험의 하위 5 % 는 `get_distribution`).
    """
    if not (catalog_material_ids or query or material):
        return await _get(ctx, "/catalog/criteria/modes")
    params: dict[str, Any] = {"limit": max_limit(limit)}
    if catalog_material_ids:
        params["catalog_material_id"] = list(catalog_material_ids)
    if query:
        params["q"] = query
    if material:
        resolved = await _resolve_material(ctx, material)
        if isinstance(resolved, dict):
            return resolved
        params["material_id"] = resolved
    for key, value in (
        ("failure_mode", failure_mode),
        ("metric", metric),
        ("test_method", test_method),
        ("max_tier", max_tier),
    ):
        if value is not None:
            params[key] = value
    if property_keys:
        params["property_key"] = list(property_keys)
    got = await _get(ctx, "/catalog/criteria", params)
    if not isinstance(got, dict) or "error" in got:
        return got
    rows = got.get("rows") or []
    return {
        "materials": got.get("materials") or [],
        "total": got.get("total"),
        **({"truncated": True} if (got.get("total") or 0) > len(rows) else {}),
        **({"notes": got["notes"]} if got.get("notes") else {}),
        "rows": [
            {
                "material": row.get("material"),
                "catalog_material_id": row.get("catalog_material_id"),
                "property": row.get("property"),
                "property_key": row.get("property_key"),
                "failure_mode": row.get("failure_mode"),
                "metric": row.get("metric"),
                "si_unit": row.get("si_unit"),
                "loading": row.get("loading"),
                "stress_component": row.get("stress_component") or {},
                "temperature_k": row.get("temperature_k"),
                "test_method": row.get("test_method"),
                "representative": _criterion_value(row.get("representative")),
                "lower": _criterion_value(row.get("lower")),
                "upper": _criterion_value(row.get("upper")),
                **({"others": row["others"]} if row.get("others") else {}),
                **({"caveat": row["caveat"]} if row.get("caveat") else {}),
            }
            for row in rows
        ],
    }


@mcp.tool()
async def find_by_property(
    ctx: Context,
    property: str,
    unit: str,
    near: float | None = None,
    min: float | None = None,
    max: float | None = None,
    term: str | None = None,
    scope: str = "all",
    limit: int = 20,
    condition: str | None = None,
    condition_unit: str | None = None,
    condition_near: float | None = None,
    condition_min: float | None = None,
    condition_max: float | None = None,
    min_tier: int | None = None,
    origins: str | None = None,
    condition_tol: float | None = None,
) -> dict[str, Any]:
    """**값으로 재료를 찾는다** — 「항복응력이 200MPa 근처인 재료」.

    ## 조건 · 등급 · 세계 (2026-09-16)

        「80 °C 에서」        condition="temperature", condition_unit="degC", condition_near=80
        「믿을 만한 것만」     min_tier=2      (1 이 가장 좋다 — 아래 표)
        「사내 실측만」        origins="measured"   (catalog · internal · measured · entered 를 쉼표로)

    조건 키는 `get_ontology().conditions` 에, 근처의 폭은 `condition_tol`(조건 단위, 온도 기본
    ±5 K). **조건 값도 단위가 필수다** — 「80」 만으로는 °C 인지 K 인지 모른다. 조건을 적지
    않은 값은 **그 조건에서 잰 것이 아니라 안 걸린다** — 상온 값을 80 °C 의 답으로 내지
    않는다. 조건을 걸었는데 빈손이면 「그 조건의 값이 없다」 고 말하고, 조건을 빼고 다시
    찾아 「상온 값은 있다」 를 덧붙여라.

    등급은 **문헌과 사내가 같은 척도**다(사내 값은 근거에서 자동 산출):

        1  실측 — 제품 문서에 인쇄된 값 · 시험 표본 3 이상 · 밀시트/데이터시트 선언
        2  규격·공인 DB · 시험 표본 1~2
        3  대표값 · 2차 인용 · 문헌에서 옮겨 적음
        4  계산·추정·가정 · 처리에 넣은 E

    답할 때 등급을 함께 말해라 — 「등급 1(표본 3) 305 MPa」.

    `property` 는 사람이 부르는 이름 그대로 준다(「항복응력」·「UTS」·「탄성계수」).
    서버가 `resolve_property` 와 같은 규칙으로 푼다.

    ## `unit` 은 필수다 — 짐작하지 마라

    값이 SI 라 단위 없이 「200」 을 걸면 **8 Pa 짜리가 나온다.** 사용자가 단위를 안
    말했으면 **물어봐라** —
    문맥에서 짐작한 단위로 답하면 조용히 틀린다.

    ## 범위

        near=200          200 ±10% (180~220)
        min=180, max=220  그 사이

    ## 한 이름에 변수가 여럿인 물성이 있다

    「Anand 점소성 상수」 하나에 9개 상수가 들어 있다 — `A`(1/s)·`h0`(MPa)·
    `Q/R`(K) 처럼 **단위까지 제각각**이다. 그런 물성은 `term` 으로 어느 변수인지
    정해야 하고, 안 주면 서버가 변수 목록과 함께 거절한다(MNX-CATALOG-0034).

    `resolve_property` 의 `parameterized` 가 참이면 그런 물성이고, `terms` 에
    고를 것이 온다. **그때 `unit` 은 그 변수의 단위**여야 한다 — 이 값들은 SI 로
    저장돼 있지 않아 서버가 환산하지 않는다.

    ## 갈리면 값을 안 찾는다

    `ambiguous` 가 참이면 `candidates` 만 온다 — **엉뚱한 물성의 정답**을 내지 않게
    사용자에게 어느 쪽인지 물어라.

    ## 결과를 읽을 때

    `world` 가 `catalog` 면 문헌값, `internal` 이면 사내 재료에 사람이 적은 값,
    `entered` 면 처리에 사람이 넣은 E(잰 값 아님),
    **`measured` 면 시험으로 잰 값**(채택된 처리 결과 — 셋 중 제일 믿을 만하다).
    잰 값은 **재료·방법별로 묶여** 온다: `count` 가 시편 수, `spread` 가 표준편차,
    `method` 가 어떻게 쟀는지(「항복강도 · offset_strain=0.002」). **방법이 다르면
    같은 물성이라도 값이 다르다** — Tg 는 DSC 와 DMA 가, 항복은 오프셋마다 다르다.
    답할 때 방법을 함께 말해라. **tier4 도 걸러 내지 않는다**(추정·가정값도 필요해서 모은 것이다).
    문헌 곡선 · 산점(S-N)의 점은 **벌마다 한 줄** — `series`(벌) · `count`(든 점) · `low`~`high`.
    `range_si` 가 실제로 건 범위다.
    """
    params: dict[str, Any] = {
        "q": property,
        "unit": unit,
        "term": term,
        "scope": scope,
        "limit": max_limit(limit),
    }
    if near is not None:
        params["near"] = near
    if min is not None:
        params["min"] = min
    if max is not None:
        params["max"] = max
    for key, value in (
        ("condition", condition),
        ("condition_unit", condition_unit),
        ("condition_near", condition_near),
        ("condition_min", condition_min),
        ("condition_max", condition_max),
        ("condition_tol", condition_tol),
        ("min_tier", min_tier),
        ("origins", origins),
    ):
        if value is not None:
            params[key] = value
    got = await _get(ctx, "/catalog/properties/search", params)
    if isinstance(got, dict) and "error" not in got:
        # `total` 은 보여 준 수다. 전부인지는 서버의 `truncated` 가 말한다.
        return _complete(got, whole=not got.get("truncated"))
    return got


@mcp.tool()
async def run_batch_processing(
    ctx: Context,
    test_run_ids: list[str],
    steps: list[dict[str, Any]] | None = None,
    recipe_key: str | None = None,
    adopt: bool = False,
    dry_run: bool = True,
    curves: str | list[str] = "first",
) -> dict[str, Any]:
    """여러 시험에 같은 처리를 돌리고 **왜 안 됐는지를 묶어 준다.**

    `steps` 를 비우고 `recipe_key` 만 주면 **서버가 그 레시피의 지금 판으로** 돈다 — 결과에
    판 번호(`recipe_revision`)와 단계 지문이 남는다. 사용 중지된 레시피는 서버가 막는다.
    `curves` 는 `first`(시험마다 첫 곡선) · `all`(측정 곡선 전부) · 곡선 키 목록.
    **미리보기(`dry_run=True`, 기본)도 서버가 실제로 돌려 본다** — 저장 · 채택 없이 건별 값과
    막힌 사유가 나온다.

    이 도구의 값은 성공보다 **실패 쪽**에 있다. 50건을 돌리면 몇 건은 반드시
    실패하는데, 지금까지는 그것을 건별로 열어 봐야 했다. 여기서는 같은 사유끼리
    묶어 돌려주므로 **「12건은 점이 성겨서, 3건은 채널 이름이 달라서」** 처럼 한
    문장으로 옮길 수 있다.

    ## 채택은 기본이 꺼져 있다

    화면의 배치는 `adopt=True` 가 기본이다 — 사람이 이미 한 건으로 단계를 맞춰 본
    뒤에 누르기 때문이다. **AI 는 그 맞춰 보는 과정을 안 거쳤으므로** 여기서는
    꺼 둔다. 켜려면 사용자가 결과를 보고 말해야 한다.

    ## 실패를 고치려 들지 마라

    「점이 5개 미만」·「R² 가 낮다」 는 고장이 아니라 판단이다(`run_processing`
    설명 참조). 구간을 넓혀 다시 돌려 억지로 값을 뽑지 말고, **무엇이 왜 막혔는지**
    를 사람에게 옮겨라.
    """
    if not steps and not recipe_key:
        return {"error": "`steps` 또는 `recipe_key` 중 하나는 있어야 합니다."}

    # **레시피의 단계는 서버가 채운다**(2026-11-14, VOC 45). 전에는 여기서 레시피를 읽어 단계를
    # 채워 보냈다 — 그 사이에 레시피가 바뀌면 다른 판으로 돌았고, 미리보기는 건수만 셌다.
    body: dict[str, Any] = {
        "test_run_ids": test_run_ids,
        "recipe_key": recipe_key,
        "adopt": adopt,
        "dry_run": dry_run,
        "curves": curves,
    }
    if steps:
        body["steps"] = steps
    answer = await _send(ctx, "POST", "/processing/batch", body)
    if not isinstance(answer, dict) or "items" not in answer:
        if isinstance(answer, dict):
            return answer
        return {"error": "배치 응답을 읽지 못했습니다."}

    # **같은 사유끼리 묶는다.** 건별로 늘어놓으면 50줄이 되고, 그 50줄에서 사람이
    # 다시 패턴을 찾아야 한다 — 그 일을 여기서 한다.
    grouped: dict[str, list[str]] = {}
    for item in answer["items"]:
        name = item.get("record_name") or str(item.get("test_run_id"))
        if item.get("status") == "ok":
            # 부분 결과 — 저장은 됐지만 빠진 값이 있다. 그 사유도 함께 묶는다.
            for one in item.get("failures") or []:
                reason = f"부분 결과 — {(one.get('message') or '').strip()}"
                grouped.setdefault(reason, []).append(name)
            # 확인할 경고(2026-11-14) — 「바로 채택」 이어도 서버가 채택을 미룬다.
            for one in item.get("warnings") or []:
                reason = f"경고 — {one.get('label')}: {(one.get('message') or '').strip()}"
                grouped.setdefault(reason, []).append(name)
            continue
        reason = (item.get("error") or "이유 없음").strip()
        grouped.setdefault(reason, []).append(name)

    answer = dict(answer)
    answer["failures_by_reason"] = [
        {"reason": reason, "count": len(names), "runs": names[:10]}
        for reason, names in sorted(grouped.items(), key=lambda one: -len(one[1]))
    ]
    if grouped:
        answer["note"] = (
            f"{answer.get('failed')}건이 안 됐습니다. **사유별로 묶어 뒀습니다** — "
            "구간을 넓혀 다시 돌리지 말고, 무엇이 왜 막혔는지 사람에게 옮기세요."
        )
    # 부분 결과(2026-11-17, VOC 58) — 처음 처리하는 시험이어도 「바로 채택」 이 미룬다.
    partial = sum(1 for item in answer["items"] if item.get("failures"))
    if partial:
        answer["note"] = (
            answer.get("note", "")
            + f" 실패한 단계가 있는 부분 결과 {partial}건"
            + (" — 채택은 미뤘습니다" if adopt else "")
            + ". 무엇이 빠졌는지 사람에게 옮기고, 채택은 사람이 보고 adopt_results 로 하세요."
        ).strip()
    warned = sum(1 for item in answer["items"] if item.get("warnings"))
    if warned:
        answer["note"] = (
            answer.get("note", "")
            + f" 확인할 경고가 있는 결과 {warned}건"
            + (" — 채택은 미뤘습니다" if adopt else "")
            + ". 경고를 사람에게 옮기고, 채택은 adopt_results 로 확인받아 하세요."
        ).strip()
    if dry_run:
        answer["dry_run"] = True
        answer["note"] = (
            "미리보기입니다 — 저장 · 채택은 하지 않았습니다. 이대로 돌리려면 dry_run=False 로 "
            "다시 부르세요(결과는 불변으로 쌓여 기존 것을 덮지 않습니다). "
            + answer.get("note", "")
        ).strip()
    return answer


@mcp.tool()
async def list_inbox(
    ctx: Context,
    status: str | None = None,
    limit: int = 20,
    scope: str | None = None,
    connector_id: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """장비가 떨어뜨린 파일들 — 시험으로 등록할 후보는 **아직 안 붙은 것**(`status` 를 비우면
    이미 등록된 것 · 버린 것도 섞인다 — 후보만 보려면 received · parsed · suggested ·
    needs_specimen 으로 거른다. `status` 는 한 번에 하나다).

    파일을 대화로 나르지 않아도 되는 길이다. 장비 PC 의 수집 에이전트가 파일을
    서버에 올려 두면, **어디에 붙일지만** 정하면 된다 — 사람이 화면에서 하는 일과
    같은 판단이다.

    `status`: received · parsed · suggested · needs_specimen · registered · failed · discarded.
    `scope` 는 mine(내 부서 커넥터, 기본) · all(전사), `connector_id` 는 커넥터 하나.
    더 있으면 `next_offset` 을 `offset` 으로.
    """
    start = max(0, offset)
    got = await _get(
        ctx,
        "/pipelines/inbox",
        {
            "status": status,
            "limit": max_limit(limit),
            # **준 것만** 간다 — 안 주면 전과 같은 요청이다(VOC 42).
            "scope": scope,
            "connector_id": connector_id,
            "offset": start or None,
        },
    )
    if isinstance(got, dict) and "error" not in got:
        shown = len(got.get("items", []))
        return _paged(got, start=start, shown=shown, total=got.get("total"))
    return got


@mcp.tool()
async def assign_inbox_item(
    ctx: Context, item_id: str, specimen_id: str, test_type: str, dry_run: bool = True
) -> dict[str, Any]:
    """인박스 파일을 **어느 시편의 어느 시험인지** 정해 준다.

    **기본이 미리보기(dry_run=True)다.**

    ## 무엇을 근거로 정하나

    파일 이름과 인박스 항목의 메타(장비·시각·조작자)가 단서다. 그것만으로 시편을
    확정할 수 없으면 **짐작하지 마라** — 「이 파일은 SECC_01__MD_02 로 보이는데
    맞습니까」 를 사람에게 물어라. 잘못 붙이면 그 곡선이 엉뚱한 재료의 물성이 되고,
    그 사실은 나중에 곡선을 열어 보기 전까지 안 드러난다.

    붙인 뒤에는 사람이 승인해야 시험이 된다(화면의 인박스). 승인 도구는 안 냈다 —
    그 판단은 사람의 것이다.
    """
    if dry_run:
        detail = await _get(ctx, f"/pipelines/inbox/{item_id}")
        if isinstance(detail, dict) and "error" in detail:
            # 항목을 못 읽었으면 미리보기가 아니다 — 오류를 `item` 안에 넣은 채 「미리보기」 로 내면 사람은
            # 붙일 항목을 본 줄 안다(2026-11-28 전반 점검).
            return detail
        return {
            "dry_run": True,
            "item": detail,
            "will_assign": {"specimen_id": specimen_id, "test_type": test_type},
            "note": (
                "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. **시편이 맞는지 "
                "사람에게 확인받으세요** — 잘못 붙이면 엉뚱한 재료의 물성이 됩니다."
            ),
        }
    return await _send(
        ctx,
        "POST",
        f"/pipelines/inbox/{item_id}/assign",
        {"specimen_id": specimen_id, "test_type": test_type},
    )


@mcp.tool()
async def inspect_device_file(
    ctx: Context, sample_text: str, header_rows: int = 1
) -> dict[str, Any]:
    """장비 파일의 **앞부분을 글자로 보내** 구조를 읽는다 — 프로파일 짓기의 첫 걸음.

    파일을 통째로 나르지 마라. **앞 몇십 줄이면 구조는 다 드러난다** — 헤더·단위
    줄·구분자·열 이름. 20만 자를 넘으면 서버가 거절한다.

    `header_rows` 만 사람이 정한다. 헤더가 몇 줄인지는 기계가 알 수 없다 — 단위가
    둘째 줄에 오는 장비가 흔하니, 그런 파일이면 2 다.

    **이미 읽을 수 있는 파일이면 `matched_profile` 이 온다.** 그러면 새로 짓지 마라 —
    같은 장비에 프로파일이 둘이면 어느 것이 이겼는지 아무도 모르게 된다.
    """
    return await _send(
        ctx,
        "POST",
        "/formats/check",
        {"sample_text": sample_text, "header_rows": header_rows},
    )


@mcp.tool()
async def check_format_profile(
    ctx: Context,
    sample_text: str,
    definition: dict[str, Any],
    header_rows: int = 1,
    test_type: str | None = None,
    expect: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """지은 정의를 표본에 대고 **검사한다** — 저장하기 전에.

    ## 「돌아는 갔다」 로 끝내지 마라

    정의가 엉뚱해도 파싱은 성공할 수 있다. 이 파서는 **모든 열을 채널로 만들고**,
    `columns` 는 「이 열을 무슨 채널이라 부를까」 를 정할 뿐이다. 그래서 이름을 안
    정해 주면 원문 이름이 그대로 채널 키가 되고, **읽히기는 하는데 처리 단계가
    `force`·`displacement` 를 못 찾는다.**

    돌려주는 `checks` 를 하나씩 보고 실패한 것을 고쳐라:

        읽기                이 정의로 표본이 읽히나
        이름을 안 정한 열     규약 밖 이름이 될 열들
        필수 채널           `test_type` 을 주면 그 시험법 계약과 대조한다
        단위                단위를 못 읽은 채널
        기대값              `expect` 를 주면 하나씩 대조한다

    ## `test_type` 과 `expect` 를 되도록 주어라

    `test_type="tensile"` 을 주면 **그 시험법이 요구하는 채널이 다 붙었는지** 본다.
    이것이 이 검사에서 가장 값진 항목이다.

    `expect` 는 사람이 아는 답이다 — 「장비 화면에 최대하중이 12.34 kN 이라고
    떴다」 를 `{"summary": {"max_force": 12.34}}` 로 주면, 지은 정의가 같은 답을
    내는지 기계가 판정한다. 그 값은 사용자에게 묻는다(`get_guide` 의 장비 파일 정의 절).
    """
    return await _send(
        ctx,
        "POST",
        "/formats/check",
        {
            "sample_text": sample_text,
            "definition": definition,
            "header_rows": header_rows,
            "test_type": test_type,
            "expect": expect,
        },
    )


@mcp.tool()
async def save_format_profile(
    ctx: Context,
    key: str,
    label: str,
    test_type: str,
    definition: dict[str, Any],
    description: str | None = None,
    workspace: str | None = None,
    priority: int | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """형식 프로파일을 저장한다 — **부서가 그 장비를 읽는 방법이 된다.**

    **`check_format_profile` 로 먼저 검사해라.** 검사 없이 저장하면 그 프로파일로
    올라온 시험의 곡선이 조용히 이상해지고, 그것은 나중에 찾기가 매우 어렵다.

    **기본이 미리보기(dry_run=True)다.**

    ## 누가 만들고 누가 고치나 (ADR 0035 3단계)

    누구나 만든다 — 토큰의 주인이 **등록자**가 되고, 등록자 · 편집을 받은 부서 · 자료
    관리자가 고친다. `workspace` 는 **등록 부서**다(권한이 아니다): 안 주면 내 소속 부서.
    파일을 자동으로 읽을 때 올린 사람 부서의 것과 부서 없는 것만 대 보므로, 등록 부서가
    곧 「어느 부서 파일에 먼저 대 보나」 다. 부서 없이 올리는 것은 자료 관리자만 한다.
    `priority`(정수, 서버 기본 0)는 같은 자리(내 부서 · 부서 없음) 안에서 큰 것부터 대 보는 차례다.

    ## 화면이 못 고치는 정의를 지을 수 있다

    화면의 편집기는 정의의 일부만 다룬다 — 실측(2026-08-26)으로 드러난 함정이
    있다: 화면으로 만든 프로파일은 단위 칸을 못 넣어 **JSON 을 영영 못 읽었다.**
    AI 는 정의를 직접 짓기 때문에 그 한계가 없는데, **그러면 사람이 화면에서 고칠
    수 없는 프로파일이 생긴다.** 복잡한 정의를 지었으면 그 사실을 사용자에게
    말해라 — 「이건 화면에서 편집이 안 될 수 있습니다」.
    """
    body: dict[str, Any] = {
        "key": key,
        "label": label,
        "test_type_key": test_type,
        "definition": definition,
        "description": description,
        "is_active": True,
    }
    # **안 줬으면 안 보낸다.** 서버는 「안 보낸 것」(= 내 소속)과 「비워 보낸 것」(= 부서
    # 없이, 자료 관리자만)을 가른다 — `None` 을 실어 보내면 평범한 사람의 저장이 403 이 된다.
    if workspace:
        body["owner_workspace_slug"] = workspace
    if priority is not None:
        body["priority"] = priority
    if dry_run:
        return {
            "dry_run": True,
            "will_save": body,
            "note": (
                "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. "
                "먼저 check_format_profile 로 검사했는지 확인하세요."
            ),
        }
    return await _send(ctx, "POST", "/formats", body)


@mcp.tool()
async def scan_deck_format(
    ctx: Context, deck_text: str, card_id: str | None = None
) -> dict[str, Any]:
    """예제 **솔버 덱**을 읽어 내보내기 정의 초안을 만든다.

    덱을 붙이려는 사람에게는 대개 그 솔버의 덱 파일이 이미 있다. 구조는 서버가
    읽고 **「이 값이 무엇인가」 만 정하면 된다** — 장비 파일 정의가 같은 문제를
    이미 그렇게 풀었다.

    ## 돌려주는 `definition` 을 그대로 이어 쓴다

    `definition` 이 **미리보기 · 저장에 바로 넘길 수 있는 정의 초안**이다(`lines` 는 화면
    폼용). 빈 `"value": ""` 는 네가 `블록.값`(예: `elastic.youngs_modulus`)으로 채울 자리,
    빈 `"rows": ""` 는 어느 표를 그릴지(예: `plastic`)다. 쓸 수 있는 블록과 값 이름은
    `list_card_blocks`, 문법은 `export_definition_grammar` 에 있다. 채웠으면
    `preview_export_profile` 로 실제 카드에 그려 보고, 맞으면 `save_export_profile`.

    ## `card_id` 를 주면 이름까지 제안한다

    덱의 숫자와 그 카드의 값이 같으면 그 칸에 `블록.값` 을 넣어 준다 — **제안일 뿐이다.**
    같은 숫자가 우연히 겹칠 수 있으니(0.3 이 푸아송비인지 다른 것인지) 사람에게 확인한다.

    ## 고정폭 필드를 조심해라

    OptiStruct(8칸)·LS-DYNA(10칸)는 **칸 폭이 곧 값의 경계**다. 한 칸 어긋나면
    솔버가 다른 값을 읽는데 오류는 안 난다 — 조용히 틀린 해석이 된다. 초안에 폭이
    잡혀 오면 그대로 두고, 바꿀 때는 사용자에게 확인해라.
    """
    body: dict[str, Any] = {"text": deck_text}
    if card_id:
        resolved = await _resolve_card(ctx, card_id)
        if isinstance(resolved, dict):
            return resolved
        body["card_id"] = resolved
    return await _send(ctx, "POST", "/fitting/export-profiles/scan", body)


@mcp.tool()
async def export_definition_grammar(ctx: Context) -> dict[str, Any]:
    """해석용 물성 정의의 **문법** — 줄 · 칸 · 형식 · 조건 · 표를 어떻게 적나.

    정본은 서버 코드의 설명이다(그대로 온다). 초안(`scan_deck_format`)을 고치거나 처음부터
    지을 때 읽는다. `formats` 가 칸 형식 이름이고, 여기 없는 이름은 저장 때 거절된다.
    기존 정의를 본보기로 보려면 `list_export_profiles(include_definitions=True)`.
    """
    return await _get(ctx, "/fitting/export-profiles/grammar")


@mcp.tool()
async def list_export_profiles(
    ctx: Context, include_definitions: bool = False
) -> dict[str, Any]:
    """저장된 **해석용 물성 정의** — 부서들이 만든 솔버 덱 형식.

    새로 짓기 전에 본다: 같은 해석 프로그램의 정의가 이미 있으면 그것을 고치거나 그대로
    쓴다(`render_card_deck` 의 `format` 이 이 `key` 다). `include_definitions=True` 면 정의
    본문까지 — 문법의 본보기로 쓸 수 있다. 코드로 만든 기본 형식은 여기 없고 카드의
    `available_formats` 에 함께 뜬다.
    """
    got = await _get(ctx, "/fitting/export-profiles")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    return {
        "count": len(rows),
        "profiles": [
            {
                "key": one.get("key"),
                "label": one.get("label"),
                "description": one.get("description"),
                "owner_workspace": one.get("owner_workspace_name"),
                "is_active": one.get("is_active"),
                "can_edit": (one.get("access") or {}).get("can_edit"),
                **({"definition": one.get("definition")} if include_definitions else {}),
            }
            for one in rows
        ],
    }


def _full_definition(
    definition: dict[str, Any], extension: str | None, describe: str | None
) -> dict[str, Any]:
    """초안에 없는 확장자 · 설명을 채운다 — **정의에 이미 있으면 그것이 이긴다.**"""
    out = dict(definition)
    if extension and not out.get("extension"):
        out["extension"] = extension.lstrip(".")
    if not out.get("describe"):
        out["describe"] = describe or "해석용 물성 정의"
    return out


@mcp.tool()
async def preview_export_profile(
    ctx: Context,
    definition: dict[str, Any],
    card_id: str,
    extension: str | None = None,
    label: str = "초안",
    units: str = DEFAULT_DECK_UNITS,
) -> dict[str, Any]:
    """정의를 **저장하지 않고** 실제 카드로 그려 본다 — 저장 전에 반드시.

    틀린 덱은 솔버가 오류로 알려 주지 않는다. 칸이 어긋나면 다른 필드로 읽히고 해석은
    그럴듯하게 돈다. 그래서 그려 보고 **사람에게 보여 준다.**

        text       그려진 덱 — 사용자가 아는 예제 덱과 나란히 견줘 보게 한다
        missing    이 카드에 없어서 못 채운 값(`블록.값`) — 정의가 틀린 게 아니라 카드가 빈 것일 수 있다
        error      정의가 문법에 안 맞거나 그릴 수 없는 이유 — 고쳐서 다시 부른다
        notes      각주(합성 표 · 첫 점 경고 등) — 사람에게 옮긴다

    `extension` 은 덱 파일 확장자(`k` · `inp` · `rad` …) — 초안에는 없으니 준다. `units` 는
    `list_unit_systems` 의 key, 기본 `mm_n_tonne`(SI 아님). **네가 숫자를 환산하지 마라.**
    """
    resolved = await _resolve_card(ctx, card_id)
    if isinstance(resolved, dict):
        return resolved
    got = await _send(
        ctx,
        "POST",
        "/fitting/export-profiles/preview",
        {
            "definition": {**_full_definition(definition, extension, None), "label": label},
            "card_id": resolved,
            "units": units,
        },
    )
    if not isinstance(got, dict):
        return {"error": "미리보기 응답을 읽지 못했습니다."}
    # **그려졌으면 `error` 칸을 뺀다.** 서버는 늘 `"error": null` 을 싣는데, 이 도구들은
    # `error` 가 있으면 실패로 읽는 관례다 — 그려진 덱을 실패로 읽게 된다(점검에서 드러났다).
    # `spans` 는 화면이 줄을 칠하는 데 쓰는 것이라 뺀다.
    got.pop("spans", None)
    if got.get("error") is None:
        got.pop("error", None)
    return got


@mcp.tool()
async def save_export_profile(
    ctx: Context,
    label: str,
    definition: dict[str, Any],
    key: str | None = None,
    extension: str | None = None,
    description: str | None = None,
    workspace: str | None = None,
    overwrite: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """해석용 물성 정의를 **저장한다** — 그 뒤로 카드의 내보내기 메뉴에 그 형식이 선다.

    **`preview_export_profile` 로 먼저 그려 보고, 사용자가 덱을 확인한 뒤에 저장해라.**
    정의는 전 부서가 쓰는 해석 파일의 모양이다. 틀리면 값이 다른 칸에 실린 채 해석이
    돈다. 저장하면 변경 이력에 「AI 경유」 로 남는다.

    **기본이 미리보기(dry_run=True)다.**

        key         비우면 서버가 짓는다(`deck_…`). 전사에서 하나다
        overwrite   같은 key 가 이미 있을 때만 — **고치는 것이다.** 남의 정의를 덮기 전에
                    사람에게 확인한다(고칠 권한이 없으면 서버가 막는다)
        workspace   등록 부서(권한이 아님). 안 주면 내 소속
        description 고칠 때 안 주면 있던 설명을 둔다(`extension` 도)

    저장된 정의로 뽑을 때는 `render_card_deck(card_id, format=key)`, 대조는 `check_card_deck`.
    """
    existing = None
    if key:
        listed = await _get(ctx, "/fitting/export-profiles")
        if isinstance(listed, dict) and "error" in listed:
            return listed
        existing = next(
            (one for one in (listed if isinstance(listed, list) else []) if one.get("key") == key),
            None,
        )
        if existing is not None and not overwrite:
            return {
                "error": f"'{key}' 정의가 이미 있습니다({existing.get('label')}).",
                "hint": "고치려는 것이면 사용자에게 확인하고 overwrite=True 로 다시 부르세요. "
                "새로 만들려는 것이면 다른 key 를 쓰세요.",
            }
    # **고칠 때 안 준 것은 있던 것을 둔다**(2026-10-04). PUT 은 설명을 통째로 바꾸므로
    # (`fitting/routes.update_export_profile`) 안 준 설명을 null 로 보내면 저장된 설명이 지워졌다.
    # 정의 안의 `describe` · `extension` 도 같은 자리에서 기본값으로 바뀌거나 빠졌다.
    stored = (existing or {}).get("definition") or {}
    full = _full_definition(
        definition,
        extension or stored.get("extension"),
        description or stored.get("describe") or (existing or {}).get("description"),
    )
    if existing is not None and description is None:
        description = existing.get("description")
    body: dict[str, Any] = {
        "label": label,
        "description": description,
        "definition": full,
    }
    # **고칠 때는 켜짐을 안 보낸다** — 꺼 둔 정의판(기본 형식의 비상용 사본)을 고치러 왔다가
    # 켜 버리면 내보내기 메뉴에 같은 형식이 두 줄 선다. 켜고 끄기는 `set_export_profile_active`
    # 로 따로 — 정의를 고치는 일에 섞이지 않게.
    if existing is None:
        body["is_active"] = True
    if dry_run:
        return {
            "dry_run": True,
            "will": "update" if existing is not None else "create",
            "key": key,
            "will_save": body,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. "
            "preview_export_profile 로 그려 본 덱을 사용자가 확인했는지 먼저 보세요.",
        }
    if existing is not None:
        return await _send(ctx, "PUT", f"/fitting/export-profiles/{key}", body)
    if key:
        body["key"] = key
    # **안 줬으면 안 보낸다.** 서버는 「안 보낸 것」(= 내 소속)과 「비워 보낸 것」(= 부서
    # 없이, 자료 관리자만)을 가른다 — `save_format_profile` 과 같은 규칙.
    if workspace:
        body["owner_workspace_slug"] = workspace
    return await _send(ctx, "POST", "/fitting/export-profiles", body)


@mcp.tool()
async def set_export_profile_active(
    ctx: Context, key: str, is_active: bool, dry_run: bool = True
) -> dict[str, Any]:
    """해석용 정의를 **켜거나 끈다** — 켜진 정의만 카드의 「내보내기」 메뉴에 선다.

    끄면 지우지 않고 메뉴에서만 내린다 — 비상용 사본(기본 형식의 정의판)을 꺼 두는 것이
    대표적인 쓰임이다. **같은 형식의 정의가 둘 켜지면 메뉴에 두 줄 선다** — 켜기 전에
    `list_export_profiles` 로 같은 솔버 · 형식이 이미 켜져 있는지 본다. 기본이 미리보기.
    """
    listed = await _get(ctx, "/fitting/export-profiles")
    if isinstance(listed, dict) and "error" in listed:
        return listed
    rows: list[dict[str, Any]] = []
    if isinstance(listed, list):
        rows = listed
    elif isinstance(listed, dict):
        rows = listed.get("items", [])
    row = next((one for one in rows if one.get("key") == key), None)
    if row is None:
        return {"error": f"그런 해석용 정의가 없습니다: {key}", "keys": [one.get("key") for one in rows]}
    if bool(row.get("is_active")) == bool(is_active):
        return {"unchanged": True, "key": key, "is_active": bool(is_active), "note": "이미 그 상태입니다."}
    if dry_run:
        return {
            "dry_run": True,
            "profile": {"key": key, "label": row.get("label"), "is_active": row.get("is_active")},
            "will": "켜기" if is_active else "끄기",
            "note": "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    return await _send(
        ctx, "POST", f"/fitting/export-profiles/{key}/active", {"is_active": bool(is_active)}
    )


@mcp.tool()
async def render_card_deck(
    ctx: Context,
    card_id: str,
    format: str,
    units: str = DEFAULT_DECK_UNITS,
    mid: int | None = None,
    with_card: str | None = None,
    fail_from_elongation: bool = False,
) -> dict[str, Any]:
    """물성 카드를 **덱 글자로 뽑는다** — 그대로 파일로 저장할 수 있는 본문.

    ## `mid` — 받는 쪽 모델의 재료 번호를 준다

    연결된 플랫폼이 자기 모델의 번호를 알면 **그 번호를 여기 넘겨라**(1~9,999,999).
    서버가 그 자리에 박아 준다. 안 주면 카드 id 에서 만든 수가 나가고, 그러면 받는
    쪽이 파일을 열어 고쳐야 한다 — 고정폭 칸을 손대는 일이다. 여러 재료를 한 파일로
    낼 것이면 이 도구가 아니라 `build_deck` 이다.

    형식 목록은 `list_unit_systems` 가 아니라 `get_card` 의 `available_formats` 에
    있다.

    `with_card` — 짝 카드(같은 재료의 카드 id). 이 카드에 없는 블록을 채운다 — r값 카드에 MD
    카드의 경화 곡선 · 탄성을 붙여 Hill 재료를 낼 때. `fail_from_elongation=True` 면 파단
    연신율로 추정한 ln(1+A) 를 파단 칸(LS-DYNA FAIL · Radioss Eps_p_max)에 넣는다 — 그 변형률에서
    요소가 지워지므로 사람이 켜라고 할 때만. 기본은 덱 주석으로만 적는다.

    ## `units` 를 사용자에게 확인하고 넘겨라

    `units` 는 `list_unit_systems()` 의 key 다. **기본은 `mm_n_tonne`(tonne · mm ·
    s · MPa)이고 SI 가 아니다** — 판재 CAE 의 관행이고 화면도 그 단위계다. 받는 쪽
    모델이 다른 계(예: LS-DYNA 의 mm·ms·kg)면 그 key 를 넘긴다. **네가 환산하지 마라**
    — 단위계를 넘겨 서버가 만들게 한다(까닭은 안내 `cards`).

    **단위가 정해진 형식은 `units` 를 안 쓴다**(2026-10-02) — AEDT · CST · Flotherm ·
    Zemax · CODE V · n·k 표 · ANSYS(전기)는 파일 형식이 SI(파장 µm · nm)를 정해 두어
    서버가 늘 그 계로 낸다. 돌려주는 `units` 가 **실제로 쓰인 계**다 — 사람에게는 그것을
    말해라(고른 계와 다르면 `units_note` 가 그렇다고 적는다).

    돌려주는 `mid` 가 덱에 실제로 박힌 번호다 — 안 줬으면 카드 id 에서 만든 수라 덱 여럿을 손으로
    합치면 겹칠 수 있다(솔버는 조용히 덮는다). 사람에게 그 번호를 말해라. `lineage` 는 재료 ·
    근거 시험이다(자세히는 `card_lineage`).
    """
    params: dict[str, Any] = {"format": format, "units": units}
    if mid is not None:
        params["mid"] = mid
    if with_card:
        params["with_card"] = with_card
    if fail_from_elongation:
        params["fail_from_elongation"] = "true"
    deck = await _get_text(ctx, f"/fitting/cards/{card_id}/export", params)
    if isinstance(deck, dict):
        return deck  # 오류 봉투
    # **실제로 쓰인 계를 돌려준다.** 고른 계를 그대로 돌려주면 SI 로 나간 AEDT 덱을 AI 가
    # 「mm·N·tonne 덱」 이라고 건넨다 — 받는 사람은 그 말을 믿는다.
    formats = await _get(ctx, "/fitting/formats")
    fixed = (
        next((one.get("fixed_units") for one in formats if one.get("key") == format), None)
        if isinstance(formats, list)
        else None
    )
    # **실제로 쓴 MID**(2026-11-17) — 전에는 받은 인자를 되돌려 안 줬으면 null 이었다.
    traced = await _get(ctx, f"/fitting/cards/{card_id}/lineage")
    known = isinstance(traced, dict) and "error" not in traced
    out: dict[str, Any] = {
        "format": format,
        "units": fixed or units,
        "mid": mid if mid is not None else (traced.get("default_mid") if known else None),
        "deck": deck,
    }
    if known:
        out["lineage"] = {
            "card_code": traced.get("card_code"),
            "material_code": traced.get("material_code"),
            "test_run_codes": [one.get("code") for one in traced.get("test_runs") or []],
        }
    if fixed and fixed != units:
        out["units_note"] = (
            f"이 형식은 단위를 파일 형식이 정합니다 — 고른 계({units})가 아니라 {fixed} 로 "
            "나왔습니다. 사람에게 그렇게 말하세요."
        )
    return out


@mcp.tool()
async def card_lineage(
    ctx: Context,
    card_id: str | None = None,
    deck: str | None = None,
    deck_path: str | None = None,
    mid: int | None = None,
) -> dict[str, Any]:
    """덱 값의 **출처를 거꾸로** — 카드 · 재료 · 근거 시험(채택 결과) · 값마다 출처.

    `card_id`(번호 `C-…` · 이름도)를 주거나, MatNexus 가 낸 덱 글자(`deck`) · 파일(`deck_path`)을
    준다 — 덱이면 머리 주석의 카드 · 문헌 재료를 MID 에 묶어 돌려준다(`mid` 로 하나만). MID 숫자만으로는
    못 찾는다(해시다). 주석이 지워진 재료는 `note` 가 말한다.
    """
    if card_id:
        resolved = await _resolve_card(ctx, card_id)
        if isinstance(resolved, dict):
            return resolved
        return await _get(ctx, f"/fitting/cards/{resolved}/lineage")
    text = deck
    if deck_path:
        file = _file_arg(deck_path, what="덱 파일")
        if isinstance(file, dict):
            return file
        # **상한까지만 읽는다**(2026-11-28) — 전에는 파일 전체(차 한 대 덱은 수백 MB)를 읽은 뒤 잘랐다.
        with file.open(encoding="utf-8", errors="replace") as handle:
            text = handle.read(BASE_DECK_MAX + 1)
    if not text:
        return {"error": "card_id 나 deck · deck_path 중 하나를 주세요."}
    body: dict[str, Any] = {"deck": text[:BASE_DECK_MAX]}
    if mid is not None:
        body["mid"] = mid
    got = await _send(ctx, "POST", "/fitting/decks/lineage", body)
    if len(text) > BASE_DECK_MAX and isinstance(got, dict) and "error" not in got:
        # 잘랐다는 것을 말한다 — 말없이 자르면 뒤쪽 *MAT 는 「계보 없음」 으로 읽힌다.
        got["truncated"] = (
            f"덱이 {BASE_DECK_MAX:,}자를 넘어 앞부분만 보았다 — 그 뒤의 *MAT 는 이 답에 없다."
        )
    return got


@mcp.tool()
async def check_card_deck(
    ctx: Context,
    card_id: str,
    format: str,
    units: str = DEFAULT_DECK_UNITS,
    expect: dict[str, float] | None = None,
    with_card: str | None = None,
    fail_from_elongation: bool = False,
) -> dict[str, Any]:
    """뽑은 덱을 **되읽어 카드와 대조한다** — 건네기 전에. `with_card` ·
    `fail_from_elongation` 은 `render_card_deck` 과 같다 — 그렇게 뽑은 덱을 점검한다.

    「돌아는 갔다」 와 「맞게 나왔다」 는 다르다. 덱은 **틀려도 오류 없이 돈다** —
    단위계를 잘못 고르거나 엉뚱한 카드를 집어도 파일은 멀쩡히 나온다.

        읽기        이 카드로 그 형식이 나오나 (안 나오면 왜)
        값          카드 값이 **그 단위계 숫자로** 덱에 있나
        표          마지막 점이 있나 (잘렸나)
        기대값       `expect` 를 주면 사람이 아는 값과 카드를 대조한다

    ## `expect` 는 SI 로 준다

    환산 자체가 검사 대상이라 **네가 환산하지 마라.** 「E 가 205 GPa 여야 한다」 는
    `{"elastic.youngs_modulus": 205e9}` 다. 사람에게 아는 값을 물어보는 편이 낫다 —
    그 답이 이 검사에서 가장 값진 항목이다.

    ## 각주를 반드시 읽어라

    `notes` 에 네킹·첫 점·합성 경고가 함께 온다. **검사가 다 통과해도 그 덱을
    그대로 쓰면 안 되는 경우가 있다** — 「첫 점이 항복점 값이 아닐 수 있습니다」 가
    그 예다. 그 문장을 사람에게 옮겨라.
    """
    body: dict[str, Any] = {"format": format, "units": units, "expect": expect or {}}
    # **준 것만** 싣는다 — 안 주면 전과 같은 본문이다(VOC 42, 서버 기본도 「없음」 · 거짓).
    if with_card:
        body["with_card"] = with_card
    if fail_from_elongation:
        body["fail_from_elongation"] = True
    return await _send(ctx, "POST", f"/fitting/cards/{card_id}/export/check", body)


#: 검증 키트 파일 하나에서 돌려줄 글자 수. 덱 본문(소성 표)이 길 수 있다 — 넘으면 자른다.
VERIFY_FILE_MAX = 20_000


@mcp.tool()
async def get_verify_kit(
    ctx: Context, card_id: str, format: str, with_card: str | None = None
) -> dict[str, Any]:
    """카드의 **1요소 검증 모델** — 솔버에 바로 돌릴 모델 · 재료 덱 · 기대 응답(README).

    늘 mm · N · tonne · 재료 번호 1 이다(1 mm 정육면체 인장). 키트가 있는 형식은 탄소성 ·
    초탄성 인장(여섯 솔버) — 없는 형식이면 서버가 이유를 말한다. 돌려주는 것은 파일마다
    이름 · 글자(`text`, 20,000자 넘으면 `truncated`). **기대값은 README 에 있다** — 사람이 솔버로
    돌린 반력을 README 와 견주게 안내한다. 파일로 건네려면 각 `text` 를 그 이름으로 저장한다.
    """
    resolved = await _resolve_card(ctx, card_id)
    if isinstance(resolved, dict):
        return resolved
    got = await _get_bytes(
        ctx, f"/fitting/cards/{resolved}/export/verify", {"format": format, "with_card": with_card}
    )
    if isinstance(got, dict):
        return got
    try:
        archive = zipfile.ZipFile(io.BytesIO(got))
    except zipfile.BadZipFile:
        return {"error": "키트를 풀지 못했습니다 — 서버가 ZIP 이 아닌 것을 줬습니다."}
    files: list[dict[str, Any]] = []
    for name in archive.namelist():
        text = archive.read(name).decode("utf-8", errors="replace")
        files.append(
            {
                "name": name,
                "chars": len(text),
                "text": text[:VERIFY_FILE_MAX],
                **({"truncated": True} if len(text) > VERIFY_FILE_MAX else {}),
            }
        )
    return {
        "card_id": resolved,
        "format": format,
        "files": files,
        "note": "README 의 기대 응답과 솔버 결과를 견주게 하세요. 단위는 mm · N · tonne.",
    }


@mcp.tool()
async def get_master_curves(ctx: Context, test_run_id: str) -> dict[str, Any]:
    """DMA 시험의 **마스터커브** — 온도 스윕을 기준 온도로 겹친 것과, 겹칠 수 있는 스윕.

    점탄성 카드·Prony 벌은 이 곡선에서 나온다. 전에는 MCP 로 「이 시험 마스터커브
    있나」 를 물으면 빈손이었다(2026-09-19).

        sweeps[]          겹칠 후보 — 온도(K)·점 수·주파수 범위. `warnings` 는 뺀 곡선과 이유
        master_curves[]   기준 온도 · 방법(wlf·arrhenius·manual) · 계수 · shifts[] · is_primary

    ## 읽는 법

    `is_primary` 가 이 시험의 **대표**다 — 재료의 글로벌 피팅이 그 곡선을 읽는다. 둘 이상
    있으면 대표를 말하고 나머지는 「다른 기준 온도로 겹친 것」 으로 적는다. `shifts[].residual`
    이 벌어지면 그 이동 모델(WLF 등)이 이 재료에 안 맞는 것이다 — 값을 옮기기 전에 사람에게
    그 사실을 말한다. 점 자체는 안 준다(화면이 그린다) — 계수와 범위로 말한다.
    """
    resolved = await _resolve_run(ctx, test_run_id)
    if isinstance(resolved, dict):
        return resolved
    test_run_id = resolved
    sweeps = await _get(ctx, f"/viscoelastic/runs/{test_run_id}/sweeps")
    if isinstance(sweeps, dict) and "error" in sweeps:
        return sweeps
    curves = await _get(ctx, f"/viscoelastic/runs/{test_run_id}/master-curves")
    if isinstance(curves, dict) and "error" in curves:
        return curves
    basis = sweeps.get("modulus_basis") if isinstance(sweeps, dict) else None
    out = {
        "test_run_id": test_run_id,
        # **E 인지 G 인지**(2026-11-28 전반 점검) — 전단으로 잰 시험이면 평형 · 순간 · 완화 계수가 G 다.
        # E 로 옮기면 약 2(1+ν) 배 틀린다.
        **({"modulus_basis": basis} if basis else {}),
        **(
            {"basis_caveat": "전단 채널(G′)로 잰 시험이다 — 값은 G 다. E 로 쓰려면 2(1+ν)G."}
            if basis == "G"
            else {}
        ),
        "sweeps": sweeps.get("items") if isinstance(sweeps, dict) else [],
        "warnings": sweeps.get("warnings") if isinstance(sweeps, dict) else [],
        "master_curves": [
            {
                "id": one.get("id"),
                "is_primary": one.get("is_primary"),
                "modulus_basis": one.get("modulus_basis"),
                "reference_temperature_k": one.get("reference_temperature_k"),
                "method": one.get("method"),
                "parameters": one.get("parameters"),
                "shifts": one.get("shifts"),
                "point_count": one.get("point_count"),
                "frequency_hz": [
                    one.get("minimum_frequency_hz"),
                    one.get("maximum_frequency_hz"),
                ],
                "source_curve_keys": one.get("source_curve_keys"),
                "notes": one.get("notes"),
            }
            for one in (curves if isinstance(curves, list) else [])
        ],
        **(
            {"caveat": "마스터커브가 없다 — build_master_curve 로 기준 온도를 골라 겹친다."}
            if not curves
            else {}
        ),
    }
    return _complete(out, whole=True)


@mcp.tool()
async def build_master_curve(
    ctx: Context,
    test_run_id: str,
    reference_temperature_k: float,
    method: str = "wlf",
    curve_keys: list[str] | None = None,
    manual_shifts: dict[str, float] | None = None,
    import_curve_key: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """DMA 온도 스윕을 **기준 온도로 겹쳐 마스터커브를 만든다** — Prony · 점탄성 카드의 출발점.

    `reference_temperature_k` 는 **잰 온도(`get_master_curves` 의 `sweeps[].temperature_k`) 중
    하나**다(K). `method`: `wlf` · `arrhenius`(이동 모델을 맞춤) · `manual`(`manual_shifts` =
    {온도 K: log10 a_T}). 장비가 이미 겹쳐 준 표를 그대로 받으려면 `import_curve_key`.
    기본이 미리보기(쓸 스윕 · 기준 온도) — 확인받은 뒤 `dry_run=False`. 만든 뒤 `shifts[].residual`
    이 벌어지면 그 이동 모델이 안 맞는 것이다 — 사람에게 말한다. 다음은 `fit_prony`.
    """
    resolved = await _resolve_run(ctx, test_run_id, write=True)
    if isinstance(resolved, dict):
        return resolved
    sweeps = await _get(ctx, f"/viscoelastic/runs/{resolved}/sweeps")
    if isinstance(sweeps, dict) and "error" in sweeps and not import_curve_key:
        return sweeps
    items = sweeps.get("items", []) if isinstance(sweeps, dict) else []
    temps = [one.get("temperature_k") for one in items]
    if not import_curve_key:
        if method not in ("wlf", "arrhenius", "manual"):
            return {"error": f"모르는 방법입니다: {method}", "methods": ["wlf", "arrhenius", "manual"]}
        if not any(abs(float(t or 0) - reference_temperature_k) < 0.05 for t in temps):
            return {
                "error": "기준 온도는 잰 온도 중 하나여야 합니다 — 없는 온도의 곡선을 지어내지 않는다.",
                "measured_temperatures_k": temps,
            }
        if method == "manual" and not manual_shifts:
            return {"error": "method=manual 이면 manual_shifts 가 필요합니다."}
    if dry_run:
        plan: dict[str, Any] = {
            "dry_run": True,
            "test_run_id": resolved,
            "reference_temperature_k": reference_temperature_k,
            "note": "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
        if import_curve_key:
            importable = await _get(ctx, f"/viscoelastic/runs/{resolved}/importable-curves")
            plan["import"] = import_curve_key
            plan["importable_curves"] = importable if isinstance(importable, list) else importable
        else:
            used = [one for one in items if not curve_keys or one.get("curve_key") in curve_keys]
            plan["method"] = method
            plan["sweeps"] = used
            plan["warnings"] = sweeps.get("warnings") if isinstance(sweeps, dict) else []
        return plan
    if import_curve_key:
        made = await _send(
            ctx,
            "POST",
            f"/viscoelastic/runs/{resolved}/master-curves/import",
            {"curve_key": import_curve_key, "reference_temperature_k": reference_temperature_k},
        )
    else:
        made = await _send(
            ctx,
            "POST",
            f"/viscoelastic/runs/{resolved}/master-curves",
            {
                "reference_temperature_k": reference_temperature_k,
                "method": method,
                "curve_keys": curve_keys,
                "manual_shifts": manual_shifts,
            },
        )
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        "id": made.get("id"),
        "method": made.get("method"),
        "reference_temperature_k": made.get("reference_temperature_k"),
        "parameters": made.get("parameters"),
        "shifts": made.get("shifts"),
        "notes": made.get("notes"),
        "note": "만들었습니다. 다음은 fit_prony(master_curve_id=id).",
    }


@mcp.tool()
async def get_prony_fits(ctx: Context, master_curve_id: str) -> dict[str, Any]:
    """마스터커브에 맞춘 **Prony 벌**(일반화 Maxwell) — 계수와, 재 본 후보 전부.

        fits[]  equilibrium_pa · instantaneous_pa · terms[{modulus_pa, relaxation_time_s}] ·
                normalized_rmse · bic · at_bound · candidates[{term_count, bic, nrmse}]

    ## 읽는 법

    **`at_bound` 가 비어 있지 않으면 관측 밖을 외삽하고 있다** — 그 완화시간은 데이터가
    정한 것이 아니다. 기본은 완화시간을 자릿수마다 못 박은 적합이고, `candidates` 를 함께 준
    이유는 **사람이 다시 고를 수 있게**다(완화시간도 맞춘 후보는 BIC 로 견준다). 값은 SI(Pa·s)다 —
    덱에 넣을 때는 `render_card_deck(units=…)` 이 바꾼다, 여기서 옮기지 마라.
    """
    got = await _get(ctx, f"/viscoelastic/master-curves/{master_curve_id}/prony")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    out = {
        "master_curve_id": master_curve_id,
        "count": len(rows),
        "fits": [
            {
                "id": one.get("id"),
                "equilibrium_pa": one.get("equilibrium_pa"),
                "instantaneous_pa": one.get("instantaneous_pa"),
                "terms": one.get("terms"),
                "normalized_rmse": one.get("normalized_rmse"),
                "bic": one.get("bic"),
                "at_bound": one.get("at_bound"),
                "candidates": [
                    {
                        "term_count": c.get("term_count"),
                        "bic": c.get("bic"),
                        "normalized_rmse": c.get("normalized_rmse"),
                        "at_bound_count": len(c.get("at_bound") or []),
                    }
                    for c in one.get("candidates") or []
                ],
                "created_at": one.get("created_at"),
            }
            for one in rows
        ],
        **(
            {"caveat": "Prony 적합이 없다 — fit_prony 로 맞춘다."}
            if not rows
            else {}
        ),
    }
    return _complete(out, whole=True)


@mcp.tool()
async def fit_prony(
    ctx: Context, master_curve_id: str, terms: int | None = None, dry_run: bool = True
) -> dict[str, Any]:
    """마스터커브에 **Prony 벌(일반화 Maxwell)을 맞춘다** — 점탄성 카드의 계수.

    `terms` 를 비우면 완화시간을 자릿수마다 못 박아 맞춘다(낮은 주파수 끝까지 고르게 — 완화시간도
    맞춘 후보는 견주게 남는다). `terms` 를 주면 그 항 수로 완화시간도 맞춘다. 기본이
    미리보기(이미 맞춘 것 수) — 확인받은 뒤 `dry_run=False`. 결과의 `at_bound` 가 비어 있지
    않으면 **관측 밖을 외삽**하는 완화시간이다 — 사람에게 반드시 말한다. 카드는
    `create_viscoelastic_card` 로 짓는다.
    """
    existing = await _get(ctx, f"/viscoelastic/master-curves/{master_curve_id}/prony")
    if isinstance(existing, dict) and "error" in existing:
        return existing
    if terms is not None and not 1 <= terms <= 12:
        return {"error": "terms 는 1~12 입니다 — 비우면 완화시간을 자릿수마다 둡니다."}
    if dry_run:
        return {
            "dry_run": True,
            "master_curve_id": master_curve_id,
            "terms": terms if terms is not None else "완화시간을 자릿수마다",
            "existing_fits": len(existing) if isinstance(existing, list) else 0,
            "note": "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    made = await _send(
        ctx, "POST", f"/viscoelastic/master-curves/{master_curve_id}/prony", {"terms": terms}
    )
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        "id": made.get("id"),
        "equilibrium_pa": made.get("equilibrium_pa"),
        "instantaneous_pa": made.get("instantaneous_pa"),
        "terms": made.get("terms"),
        "normalized_rmse": made.get("normalized_rmse"),
        "at_bound": made.get("at_bound"),
        "note": "맞췄습니다. at_bound 가 있으면 외삽입니다 — 사람에게 말하세요. 카드는 "
        "create_viscoelastic_card 로.",
    }


@mcp.tool()
async def list_formulas(ctx: Context, kind: str | None = None) -> dict[str, Any]:
    """등록된 **계산식** — 부서가 식 한 줄로 더한 적합식·값 단계·열 단계(ADR 0030).

    「계산식은 데이터다」 로 만들어 두고 AI 는 그 데이터를 못 봤다(2026-09-19). 처리
    단계 목록(`list_processing_steps`)에 `formula.<key>` 로 섞여 나오긴 했지만, 식이
    무엇인지·변수가 어디서 오는지는 여기서만 보인다.

        kind   family(적합식) · scalar_step(값 단계) · column_step(열 단계) · 비우면 전부

    `registry_key` 가 처리 레시피·`preview_card_fit` 에 넣는 이름이다(`formula.<key>`).
    `version` 이 오른 식은 옛 판으로 저장된 결과와 값이 다를 수 있다 — 결과는 옛 판을
    든 채 그대로다. `enabled: false` 는 새로 쓰지 말라는 표시다.
    """
    got = await _get(ctx, "/formulas")
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    if kind:
        rows = [one for one in rows if one.get("kind") == kind]
    out = {
        "count": len(rows),
        "formulas": [
            {
                "key": one.get("key"),
                "registry_key": one.get("registry_key"),
                "kind": one.get("kind"),
                "kind_label": one.get("kind_label"),
                "label": one.get("label"),
                "expression": one.get("expression"),
                "describe": one.get("describe"),
                "variables": one.get("variables"),
                "parameters": one.get("parameters"),
                "result": one.get("result"),
                "x_column": one.get("x_column"),
                "y_column": one.get("y_column"),
                "block": one.get("block"),
                "applies_to": one.get("applies_to"),
                "version": one.get("version"),
                "enabled": one.get("enabled"),
            }
            for one in rows
        ],
    }
    return _complete(out, whole=True)


@mcp.tool()
async def formula_vocabulary(ctx: Context) -> dict[str, Any]:
    """식에 적을 수 있는 **이름** — 열·스칼라·블록·함수. 식을 짓기 **전에** 본다.

    변수 이름을 지어 적으면 식은 문법을 통과하고 **돌 때** 「그런 열이 없다」 로 멎는다.
    열·스칼라 항목의 `made_by` 가 그 이름을 **어느 처리 단계가 내는지**다 — 그 단계가
    레시피에 없으면 그 변수도 없다. 함수 목록 밖의 함수는 안 된다(안전한 평가기다).
    `inputs` 는 그 시험의 시편 치수 · 조건 — 열 식에서도 수 하나로 쓴다.
    """
    return await _get(ctx, "/formulas/vocabulary")


@mcp.tool()
async def preview_formula(
    ctx: Context, spec: dict[str, Any], result_id: str
) -> dict[str, Any]:
    """식을 **저장하지 않고** 실제 채택 결과 하나에 돌려 본다 — 저장은 사람이 화면에서.

    문법은 맞는데 뜻이 틀린 식(축을 바꿔 적음 · 단위가 천 배)은 돌려 봐야 드러난다.
    `draft_test_type` 과 같은 태도다 — 식은 그 부서가 앞으로 따르는 계산이라 AI 가
    등록할 것이 아니고, **초안과 검사까지**가 이 도구의 몫이다.

        spec        `list_formulas` 의 한 항목과 같은 모양 — key · kind · label · expression ·
                    variables[{name, unit}] · parameters[{name, unit, initial, lower, upper}]
                    (적합식) · result{key, label, si_unit}(단계) · x_column/y_column · block
        result_id   실제 처리 결과 — `get_test_run(...).adopted_result_id` 에 있다

    돌려주는 것: `ok` · `message` · 적합식이면 계수와 `r_squared` · 값 단계면 `value` ·
    열 단계면 앞 몇 점(`sample`). **`ok` 가 참이라도 뜻이 맞는지는 사람이 본다** — 결과
    값을 관행 단위로 바꿔(`convert_unit`) 사람에게 보이고, 「이대로 등록하시겠습니까」
    는 화면에서 한다.
    """
    return await _send(ctx, "POST", "/formulas/preview", {"spec": spec, "result_id": result_id})


@mcp.tool()
async def draft_test_type(
    ctx: Context, key: str, label: str, channels: list[dict[str, Any]]
) -> dict[str, Any]:
    """새 시험법 **초안**을 만든다 — **저장하지 않는다.**

    시험 정의는 다른 둘과 성격이 다르다:

    - **검증할 방법이 없다.** 프로파일은 표본에 대 보면 되고 덱은 렌더해 보면
      되는데, 시험법은 만들어서 시험을 붙여 봐야 안다.
    - **되돌리기 어렵다.** 한번 시험이 붙기 시작하면 정의를 고칠 때 이미 붙은
      시험의 뜻이 바뀐다.
    - **채널 이름이 서버 계약이다.** 같은 이름은 같은 차원·단위여야 한다.

    그래서 이 도구는 **초안과 충돌 검사까지만** 한다. 저장은 `save_test_type` 으로
    따로 한다 — 이 초안을 사람에게 보이고 그 부서의 판단을 받은 뒤에.

    돌려주는 `conflicts` 를 반드시 사람에게 옮겨라: 같은 채널 이름이 다른 시험법에
    다른 단위로 이미 있으면, 그 이름을 쓰면 안 된다.
    """
    existing = await _get(ctx, "/test-types")
    if isinstance(existing, dict) and "error" in existing:
        return existing
    conflicts = _test_type_conflicts(existing, key, channels, updating=False)
    return {
        "draft": {"key": key, "label": label, "channels": channels},
        "conflicts": conflicts,
        "note": (
            "**저장하지 않았습니다.** 시험법은 검증할 방법이 없고 한번 시험이 붙으면 "
            "되돌리기 어렵습니다 — 이 초안을 사람에게 보이고, 확인받으면 save_test_type 으로 "
            "저장하세요."
            + (" 충돌을 먼저 해결해야 합니다." if conflicts else "")
        ),
    }


def _test_type_conflicts(
    existing: Any, key: str, channels: list[dict[str, Any]], *, updating: bool
) -> list[dict[str, Any]]:
    """같은 키(새로 지을 때) · 같은 채널 이름의 다른 단위 — 시험법 사이의 계약."""
    conflicts: list[dict[str, Any]] = []
    for one in existing or []:
        if one.get("key") == key:
            if not updating:
                conflicts.append({"kind": "키 중복", "detail": f"'{key}' 시험법이 이미 있습니다."})
            continue
        for channel in one.get("channels") or []:
            for wanted in channels:
                if channel.get("key") != wanted.get("key"):
                    continue
                if channel.get("si_unit") != wanted.get("si_unit"):
                    conflicts.append(
                        {
                            "kind": "채널 단위 충돌",
                            "detail": (
                                f"'{channel['key']}' 는 '{one.get('key')}' 에서 "
                                f"{channel.get('si_unit')} 인데 {wanted.get('si_unit')} 로 "
                                "지으려 합니다 — 같은 이름은 같은 단위여야 합니다."
                            ),
                        }
                    )
    return conflicts


@mcp.tool()
async def save_test_type(
    ctx: Context,
    key: str,
    label: str,
    abbr: str,
    channels: list[dict[str, Any]],
    conditions: list[dict[str, Any]] | None = None,
    description: str | None = None,
    parser_key: str | None = None,
    is_active: bool | None = None,
    owner_workspace_slug: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """시험 종류(시험법)를 **저장한다** — 없으면 새로, 있으면 고친다. `draft_test_type` 뒤에 온다.

        channels    [{key, label, dimension, si_unit, is_required}] — 같은 이름은 같은 단위
        conditions  [{key, label, value_type(number|text|choice|date|boolean), si_unit?, is_required}]
        abbr        약호(TEN · DMA)      parser_key  비우면 형식 정의로 읽는다
        owner_workspace_slug  새로 만들 때 등록 부서 — 안 주면 내 소속 부서(화면과 같다),
                    ""(빈 글자)면 부서 없이(자료 관리자만)

    고칠 때 채널은 전부 다시 준다. 비운 칸은 지금 값을 둔다. 시험이 붙은 시험법은 서버가
    못 바꾸는 칸을 막는다. 기본이 미리보기(새로/고침 · 충돌 · 바뀌는 채널) — 시험이 붙으면
    되돌리기 어려우니 **사람에게 보이고 확인받은 뒤** `dry_run=False`.
    """
    existing = await _get(ctx, "/test-types")
    if isinstance(existing, dict) and "error" in existing:
        return existing
    current = next((one for one in existing or [] if one.get("key") == key), None)
    conflicts = _test_type_conflicts(existing, key, channels, updating=current is not None)
    # **안 준 칸은 지금 값으로** — PUT 은 통째로 바꾸므로, 보내지 않은 칸이 기본값(상한 없음 ·
    # 켜짐)으로 조용히 덮인다(AGENTS.md 「안 보낸 것과 비운 것」).
    was = current or {}

    def _ordered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 화면 편집기와 같게 차례대로 10씩 — 안 매기면 전부 0 이라 순서가 흩어진다.
        return [{**row, "sort_order": row.get("sort_order", index * 10)} for index, row in enumerate(rows)]

    body: dict[str, Any] = {
        "label": label,
        "abbr": abbr,
        "channels": _ordered(channels),
        "conditions": _ordered(conditions if conditions is not None else was.get("conditions") or []),
        "description": description if description is not None else was.get("description"),
        "parser_key": parser_key if parser_key is not None else was.get("parser_key"),
        "is_active": is_active if is_active is not None else bool(was.get("is_active", True)),
        "max_upload_bytes": was.get("max_upload_bytes"),
    }
    if dry_run:
        plan: dict[str, Any] = {
            "dry_run": True,
            "mode": "update" if current else "create",
            "will_save": {"key": key, **body},
            "conflicts": conflicts,
            "note": "이 미리보기를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요."
            + (" 충돌을 먼저 해결해야 합니다." if conflicts else ""),
        }
        if not current:
            plan["owner_workspace"] = (
                "내 소속 부서"
                if owner_workspace_slug is None
                else owner_workspace_slug or "부서 없음(자료 관리자만)"
            )
        if current:
            before = {str(one.get("key")) for one in current.get("channels") or []}
            after = {str(one.get("key")) for one in channels}
            plan["channels_added"] = sorted(after - before)
            plan["channels_removed"] = sorted(before - after)
        return plan
    if conflicts:
        return {"error": "충돌이 있어 저장하지 않았습니다.", "conflicts": conflicts}
    if current:
        saved = await _send(
            ctx,
            "PUT",
            f"/test-types/{key}",
            {**body, "expected_revision": current.get("revision")},
        )
    else:
        create: dict[str, Any] = {**body, "key": key}
        # **안 준 것과 비운 것을 가른다**(2026-12-22, 기능 점검 M1). 늘 None 을 실어 보내던 때
        # 서버가 「부서 없이」 로 읽어 일반 사용자는 403, 관리자는 부서 없는 시험법이 조용히
        # 생겼다 — 화면은 소속 부서다. 안 주면 칸을 안 싣고, 빈 글자면 부서 없이 보낸다.
        if owner_workspace_slug is not None:
            create["owner_workspace_slug"] = owner_workspace_slug or None
        saved = await _send(ctx, "POST", "/test-types", create)
    if isinstance(saved, dict) and "error" in saved:
        return saved
    return {
        "key": saved.get("key"),
        "label": saved.get("label"),
        "revision": saved.get("revision"),
        "note": "저장했습니다." + (" 이제 이 종류로 시험을 올릴 수 있습니다." if not current else ""),
    }


#: 인장 표준 단계 — **순서가 규칙이다.** 프론트의 `standard.ts` 가 정본이고,
#: `tests/architecture/test_mcp_standard.py` 가 그쪽과 어긋나면 실패한다.
#:
#: **재는 단계가 재샘플보다 앞이다.** 금속은 항복이 변형률 0.002 언저리인데
#: 곡선은 0.4 까지 간다 — 400점을 전 구간에 고르게 뿌리면 항복 전에 한두 점만
#: 남아 탄성계수가 안 나온다(실측 2026-09-11: 실제 곡선 5건 전부 그랬다).
TENSILE_STANDARD: tuple[str, ...] = (
    "tensile.engineering",
    "tensile.break_cut",
    "curve.sort_unique",
    "tensile.strength",
    "tensile.elastic_modulus",
    "tensile.proof_stress",
    "tensile.necking_candidate",
    "curve.resample",
    "curve.crop",
    "tensile.true_plastic",
    "curve.sort_unique",
    "curve.monotone",
    "curve.resample",
)

#: 시험법마다의 표준 순서(2026-10-16 굽힘 · 압축). 화면의 `STARTERS` 와 같은 차례다.
STANDARD_ORDERS: dict[str, tuple[str, ...]] = {
    "tensile": TENSILE_STANDARD,
    "flexural": ("flexural.engineering", "flexural.modulus", "flexural.strength"),
    "compression": ("compression.engineering", "compression.modulus", "compression.indices"),
}


def _param_brief(item: dict[str, Any]) -> str:
    """인자 하나를 한 줄로 — 이름 (단위), 기본값이 `@` 참조면 그것까지.

    서버는 `@` 기본값을 채우지 않는다(화면이 채워 보낸다). 안 보이면 AI 는 `support_span` 이
    「값이 필요합니다」 로 멈춘 뒤에야 무엇을 적을지 찾아 나선다(2026-10-16 굽힘에서 실측).
    """
    text = f"{item.get('name')} ({item.get('unit')})" if item.get("unit") else str(item.get("name"))
    default = item.get("default")
    if isinstance(default, str) and default.startswith("@"):
        text += f" = {default}"
    return text


@mcp.tool()
async def list_processing_steps(
    ctx: Context, test_type: str | None = None, step: str | None = None
) -> dict[str, Any]:
    """**돌릴 수 있는 처리 단계와 그 인자.** 단계를 짜기 전에 여기부터 본다.

    실측(2026-09-11): 이 도구가 없어서 MCP 로는 **어떤 단계가 있는지 물을 데가
    없었다.** 이름을 지어내면 「등록되지 않은 처리 단계입니다」 로 막히는데,
    화면과 달리 목록을 볼 자리가 없으니 거기서 길이 끊긴다.

    `step` 을 주면 그 하나를 **인자까지** 자세히 준다. 안 주면 이름·라벨·인자
    이름만 간추린다 — 열여섯 단계의 인자를 다 펼치면 그것만으로 문맥이 찬다.

    `test_type` 은 그 시험법에 걸리는 것만 고른다(`tensile` · `dma_sweep` …).

    ## 표준 순서를 지어내지 마라

    `standard` 에 인장 표준 순서가 함께 온다. **그 순서에는 이유가 있다** —
    특히 「균등 격자로 재샘플」 은 **재는 단계 뒤**여야 한다. 앞에 두면 탄성계수·
    항복강도가 잰 점이 아니라 격자점으로 계산되고, 항복 전 구간에 점이 한두 개만
    남아 값이 아예 안 나온다.

    부서가 저장해 둔 레시피가 있으면 그쪽이 먼저다(`list_recipes`) — 다르게
    돌린 결과는 서로 견줄 수가 없다.
    """
    got = await _get(ctx, "/processing/steps", {"test_type": test_type})
    if isinstance(got, dict) and "error" in got:
        return got
    rows = got if isinstance(got, list) else []
    if step:
        found = next((one for one in rows if one.get("id") == step), None)
        if found is None:
            # **있는 것을 함께 준다.** 「없다」 만 들으면 다음에 무엇을 부를지
            # 알 방법이 없다 — 이 도구를 만든 이유가 그것이다.
            return {
                "error": f"그런 단계가 없습니다: {step}",
                "known": [one.get("id") for one in rows],
            }
        return {"step": found}
    return {
        "count": len(rows),
        "steps": [
            {
                "id": one.get("id"),
                "label": one.get("label"),
                "applies_to": one.get("applies_to") or "전부",
                # 단위를 이름 옆에 적는다 — 인자는 SI 라 `0.2` 와 `0.002` 가 다른 값이다.
                "params": [_param_brief(item) for item in one.get("params") or []],
            }
            for one in rows
        ],
        "standard": list(STANDARD_ORDERS.get(test_type or "tensile", TENSILE_STANDARD)),
        "note": (
            "`standard` 는 그 시험법의 표준 순서다(인장 · 굽힘 · 압축, 없으면 인장). **재샘플은 "
            "재는 단계 뒤에 둔다** — 앞에 두면 탄성계수가 격자점으로 계산돼 값이 안 나온다. "
            "**인자는 SI 다** — 변형률 0.2% 는 0.002, 응력은 Pa. `= @…` 가 붙은 인자는 "
            "**그 참조를 직접 적어 보낸다** — 서버는 기본값을 채우지 않는다."
        ),
    }


@mcp.tool()
async def list_processing_inputs(ctx: Context, test_run_id: str) -> dict[str, Any]:
    """이 시험에 **바깥에서 들어오는 값** — `@` 로 참조할 수 있는 것들.

    시편 치수(게이지 길이·폭·두께)와 단면적, 재료에 적어 둔 물성이 여기로 온다.
    단계 옵션에 `"@specimen_area"` 처럼 적으면 그 값이 꽂힌다.

    **이름을 외우지 마라.** 규격이 칸을 더하면 목록이 달라진다 — 환봉 규격은
    직경을, DMA 규격은 자유 길이를 준다. 없는 이름을 적으면 그 단계에서 멈춘다.

    이름에 「(재료 스펙)」·「(규격 공칭)」 이 붙은 것은 **그 시편에서 잰 값이
    아니다.** 그대로 써도 되지만, 답에 옮길 때는 그 사실을 함께 적어라.

    `standard_defaults` 는 시편 규격이 정한 처리 옵션이다(D790 → 접선) — 단계를 짤 때 쓴다.
    """
    listed = _listed(
        await _get(ctx, "/processing/inputs", {"test_run_id": test_run_id}), "inputs"
    )
    if "error" in listed:
        return listed
    # **규격이 정한 방법도 함께 준다**(2026-10-16). 화면은 이것으로 기본 순서를 채우는데, AI 는
    # 안 보면 굽힘을 늘 기본(현)으로 돌려 D790 시편에서 몇 % 다른 탄성률을 낸다.
    defaults = await _get(ctx, "/processing/defaults", {"test_run_id": test_run_id})
    if isinstance(defaults, dict) and "error" not in defaults:
        listed = {
            **listed,
            "standard": defaults.get("standard"),
            "standard_defaults": defaults.get("steps") or {},
        }
    return listed


@mcp.tool()
async def list_commissions(
    ctx: Context,
    scope: str = "all",
    status: str | None = None,
    q: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """측정 의뢰 목록 — 「누가 무엇을 왜 재 달라고 했고 어디까지 됐나」(v1.234).

        scope   ours(우리 부서가 낸 것·받은 것) · mine(내가 낸 것) ·
                received(우리 부서가 받은 것) · all(전사)
        status  draft · submitted(접수 대기) · accepted · in_progress · on_hold ·
                delivered(결과 전달) · closed · rejected
        offset  더 있으면 `next_offset` 을 여기로

    **낸 것은 전원이 본다**(ADR 0035 3단계) — 작성 중인 것만 낸 사람의 것이다. 다만
    **움직이고 말을 보태는 것은 낸 쪽과 받는 쪽**이다: 남의 부서 의뢰는 읽기만 된다.
    한 건을 열려면 `get_commission`. 의뢰에서 시험·값으로 내려가는 길은 `get_ontology`
    의 레시피(`commission` → `item_of` → `requested_by`).
    """
    params: dict[str, Any] = {"scope": scope, "limit": max_limit(limit)}
    if status:
        params["status"] = status
    if q:
        params["q"] = q
    start = max(0, offset)
    if start:
        params["offset"] = start
    got = await _get(ctx, "/commissions", params)
    if isinstance(got, dict) and "error" not in got:
        shown = len(got.get("items", []))
        return _paged(got, start=start, shown=shown, total=got.get("total"))
    return got


@mcp.tool()
async def get_commission(ctx: Context, commission_id: str) -> dict[str, Any]:
    """의뢰 한 건 — 항목(시험 종류·조건·수량·받을 것)·붙은 시험·진행률·이력.

    `progress` 가 {total, linked, done} 이다: 항목 수량 합 · 붙은 시험 · 채택된 결과.
    `items[].runs` 에 붙은 시험이, `events` 에 누가 언제 무슨 말로 옮겼는지가 있다.
    `allowed` 가 **이 사람이 지금 옮길 수 있는 상태**다(낸 쪽 · 받는 쪽이 다르다) —
    옮기기는 `change_commission_status`, 담당은 `assign_commission`, 시험 붙이기는
    `link_commission_run`.
    """
    return await _get(ctx, f"/commissions/{commission_id}")


async def _resolve_lab(ctx: Context, lab: str) -> dict[str, Any]:
    """받는 부서 — **이름을 줘도 받아 준다.** 못 찾거나 여럿이면 후보를 준다."""
    found = await _get(ctx, "/workspaces/options")
    if isinstance(found, dict) and "error" in found:
        return found
    rows = found if isinstance(found, list) else []
    needle = str(lab).strip().lower()
    exact = [one for one in rows if str(one.get("slug", "")).lower() == needle]
    if exact:
        return {"slug": exact[0]["slug"], "name": exact[0]["name"], "path": exact[0]["path"]}
    near = [
        one
        for one in rows
        if needle in str(one.get("name", "")).lower()
        or needle in str(one.get("path", "")).lower()
    ]
    if len(near) == 1:
        return {"slug": near[0]["slug"], "name": near[0]["name"], "path": near[0]["path"]}
    return {
        "error": f"받는 부서를 못 정했습니다: {lab}",
        "candidates": [
            {"slug": one["slug"], "name": one["name"], "path": one["path"]}
            for one in (near or rows)[:15]
        ],
        "hint": "slug 로 다시 부르세요 — 같은 이름의 팀이 본부마다 있을 수 있습니다.",
    }


async def _lab_suggestions(ctx: Context, items: list[dict[str, Any]]) -> dict[str, Any]:
    """받는 부서 추천 — 항목을 할 보유 장비가 있는 부서(TestScope, ADR 0069 C). 읽기만 한다."""
    got = await _send(ctx, "POST", "/commissions/lab-suggestions", lab_choice.asked(items))
    return lab_choice.shaped(got)


@mcp.tool()
async def create_commission(
    ctx: Context,
    title: str,
    purpose: str,
    items: list[dict[str, Any]],
    lab: str | None = None,
    sample_id: str | None = None,
    material_hint: str | None = None,
    sample_plan: str | None = None,
    due_on: str | None = None,
    priority: str = "normal",
    submit: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """측정 의뢰를 만든다 — 「이 물성이 없으니 재 달라」 의 끝.

    `measurement_gaps` · `property_coverage` 가 「없다」 고 답했을 때 거기서 멈추지
    말고 여기까지 온다. 없는 값을 채우는 길은 문헌을 뒤지는 것 아니면 **재는 것**이다.

    ## 낼 것인가 — `submit`

    기본(`submit=False`)은 **작성 중(draft)** 이라 받는 부서에 안 보인다. `submit=True` 면
    만들면서 바로 **접수 대기로 낸다** — 받는 부서에 알림이 가고 그쪽 일정이 잡히는
    약속이다. 내는 것은 **사람이 「내라」 고 말했을 때만** 켠다. 작성 중으로 만든 것을
    나중에 내려면 `change_commission_status(id, "submitted")`.

    **기본이 미리보기(dry_run=True)다.** 무엇이 적힐지 사람에게 보이고 나서 만든다.

    **받는 부서(`lab`)를 모르면 비우고 미리보기** — `lab_suggestions` 가 그 항목을 할 장비가
    있는 부서(TestScope)다. 고르는 것은 사람이고, `unresolved` 항목은 추천에서 빠졌다.

    ## 무엇을 재는가

        sample_id       등록된 시료. `search_materials` → `get_material` 의 시료에서.
        material_hint   아직 등록 안 된 새 재료면 이름·등급·업체·두께를 글로.

    둘 중 하나는 있어야 한다.

    ## 항목(`items`)

    한 항목이 「이 시험 종류를 이 조건으로 n 개」 다. 칸:

        test_type_key   tensile · dma … (`list_processing_steps` 의 applies_to 참고)
        property_hint   무슨 시험으로 잴지 모르면 **물성 이름**을 글로. 받는 쪽이 정한다
        conditions      온도·속도 같은 조건. 단위는 `condition_units` 에 따로
        condition_units {"temperature": "degC"} — **SI 로 손수 바꾸지 마라**, 서버가 한다
        orientations    ["MD", "TD"] · 비우면 방향 무관
        count           시편 수(기본 1)
        deliverable     받을 것 — 카드 블록 키(hardening …) 또는 "curves"
        note            그 항목에만 붙는 말

    둘(`test_type_key` · `property_hint`) 중 하나는 있어야 한다. **모르는 것을 지어
    적지 마라** — 「무엇을 재는지」 를 글로 적는 길이 따로 있는 이유가 그것이다.

    **`conditions` 의 키는 `list_condition_fields(test_type)` 에서 본다.** 지어 적은
    키는 거절되거나, 더 나쁘게는 조건 검색에 안 걸린다.
    """
    if not lab:
        return {
            "error": "받는 부서(lab)를 정하세요 — 사람에게 추천을 보이고 고르게 하세요.",
            "lab_suggestions": await _lab_suggestions(ctx, items),
        }
    resolved = await _resolve_lab(ctx, lab)
    if "error" in resolved:
        return {**resolved, "lab_suggestions": await _lab_suggestions(ctx, items)}
    body: dict[str, Any] = {
        "title": title,
        "purpose": purpose,
        "lab_workspace_slug": resolved["slug"],
        "sample_id": sample_id,
        "material_hint": material_hint,
        "sample_plan": sample_plan,
        "due_on": due_on,
        "priority": priority,
        "items": items,
        # 사람이 「내라」 고 했을 때만 참 — 받는 부서에 알림이 가고 일정이 잡힌다.
        "submit": bool(submit),
    }
    if dry_run:
        suggested = await _lab_suggestions(ctx, items)
        return {
            "dry_run": True,
            "will_create": {**body, "lab": resolved},
            "lab_suggestions": suggested,
            # TestScope 에 물을 수 있을 때만 참 · 거짓 — 못 물었으면 「모름」 이다(ADR 0069).
            "lab_is_suggested": lab_choice.is_suggested(resolved["slug"], suggested),
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. "
            + (
                "**만들면서 접수 대기로 냅니다** — 받는 부서에 알림이 갑니다."
                if submit
                else "**작성 중**으로 생겨 받는 부서에는 안 보입니다."
            ),
        }
    made = await _send(ctx, "POST", "/commissions", body)
    if isinstance(made, dict) and "error" in made:
        return made
    return {
        **made,
        "note": (
            f"접수 대기로 냈습니다. 사람에게 /commissions/{made.get('id')} 를 보여 주세요."
            if submit
            else f"작성 중으로 만들었습니다. 사람에게 /commissions/{made.get('id')} 를 보여 "
            "주고, 내려면 change_commission_status(id, \"submitted\") 로."
        ),
    }


async def _commission(ctx: Context, commission_id: str) -> dict[str, Any]:
    """의뢰 상세 — 옮길 수 있는 상태 · 담당 후보 · 붙일 시험 후보가 함께 온다."""
    got = await _get(ctx, f"/commissions/{commission_id}")
    if not isinstance(got, dict):
        return {"error": "의뢰를 읽지 못했습니다."}
    return got


def _commission_brief(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "status": item.get("status"),
        "status_label": item.get("status_label"),
        "lab": (item.get("lab_workspace") or {}).get("name"),
        "assignee": (item.get("assignee") or {}).get("name"),
        "progress": item.get("progress"),
    }


@mcp.tool()
async def change_commission_status(
    ctx: Context,
    commission_id: str,
    status: str | None = None,
    note: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """측정 의뢰의 상태를 옮긴다 — submitted(의뢰 내기) · accepted(접수) · in_progress ·
    on_hold(보류) · delivered(결과 전달) · closed(완료) · rejected(반려) · draft(되돌림).

    갈 수 있는 곳은 서버가 정한다(미리보기의 `allowed` — 낸 쪽 · 받는 쪽이 다르다). 접수 ·
    보류 · 결과 전달 · 반려는 `note` 필수. `status` 를 비우고 `note` 만 주면 말만 보탠다.
    기본이 미리보기 — 두 부서 사이의 약속이라 사람에게 보이고 확인받은 뒤 `dry_run=False`.
    """
    item = await _commission(ctx, commission_id)
    if "error" in item:
        return item
    allowed = [str(one) for one in item.get("allowed") or []]
    labels = item.get("allowed_labels") or {}
    needs_note = [str(one) for one in item.get("note_required") or []]
    brief = _commission_brief(item)
    if status is None and not note:
        return {"error": "status 나 note 중 하나는 있어야 합니다.", "commission": brief}
    if status is not None and status not in allowed:
        return {
            "error": f"지금 상태에서 '{status}' 로 옮길 수 없습니다.",
            "commission": brief,
            "allowed": {key: labels.get(key, key) for key in allowed},
        }
    if status in needs_note and not (note or "").strip():
        return {"error": f"'{labels.get(status, status)}' 은 말(note)이 필요합니다.", "commission": brief}
    if dry_run:
        return {
            "dry_run": True,
            "commission": brief,
            "will": (
                f"{brief['status']} → {status}({labels.get(status, status)})"
                if status
                else "상태는 그대로 — 말만 보탠다"
            ),
            "note_to_leave": note,
            "allowed": {key: labels.get(key, key) for key in allowed},
            "hint": "이 미리보기를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    done = await _send(
        ctx, "POST", f"/commissions/{commission_id}/events", {"status": status, "note": note}
    )
    if isinstance(done, dict) and "error" in done:
        return done
    return {"commission": _commission_brief(done), "note": "옮겼습니다."}


@mcp.tool()
async def assign_commission(
    ctx: Context, commission_id: str, assignee: str | None, dry_run: bool = True
) -> dict[str, Any]:
    """측정 의뢰의 **담당자**를 정한다(받는 부서 쪽). `assignee` 를 비우면 담당을 비운다.

    `assignee` 는 사람 id 나 **이름**이다 — 미리보기가 받는 부서 멤버(`assignees`)에서 찾아
    준다. 못 찾거나 여럿이면 후보를 준다. 받는 쪽이 아니면 서버가 거절한다(`can_assign`).
    기본이 미리보기다.
    """
    item = await _commission(ctx, commission_id)
    if "error" in item:
        return item
    brief = _commission_brief(item)
    if not item.get("can_assign"):
        return {"error": "이 의뢰의 담당을 정할 수 없습니다 — 받는 부서 쪽만 정합니다.", "commission": brief}
    people = item.get("assignees") or []
    target: dict[str, Any] | None = None
    if assignee:
        needle = str(assignee).strip().lower()
        exact = [one for one in people if str(one.get("id")) == assignee]
        near = exact or [one for one in people if needle in str(one.get("name", "")).lower()]
        if len(near) != 1:
            return {
                "error": f"담당자를 못 정했습니다: {assignee}",
                "candidates": [{"id": one.get("id"), "name": one.get("name")} for one in (near or people)],
            }
        target = near[0]
    if dry_run:
        return {
            "dry_run": True,
            "commission": brief,
            "will": f"담당 {brief.get('assignee') or '없음'} → {(target or {}).get('name') or '없음'}",
            "hint": "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    done = await _send(
        ctx,
        "POST",
        f"/commissions/{commission_id}/assignee",
        {"assignee_id": (target or {}).get("id")},
    )
    if isinstance(done, dict) and "error" in done:
        return done
    return {"commission": _commission_brief(done), "note": "담당을 정했습니다."}


@mcp.tool()
async def link_commission_run(
    ctx: Context,
    commission_id: str,
    item_id: str,
    test_run_id: str,
    unlink: bool = False,
    dry_run: bool = True,
) -> dict[str, Any]:
    """측정 의뢰의 항목에 **시험을 붙인다**(`unlink=True` 면 뗀다) — 받는 부서 쪽, 접수 뒤.

    붙일 수 있는 시험은 미리보기의 `candidates` 다(같은 시료 · 같은 시험 종류 · 아직 어느
    항목에도 안 붙은 것). 붙은 시험의 채택된 결과가 의뢰 진행률이 된다. 기본이 미리보기다.
    """
    item = await _commission(ctx, commission_id)
    if "error" in item:
        return item
    brief = _commission_brief(item)
    if not item.get("can_link"):
        return {"error": "이 의뢰에 시험을 붙이거나 뗄 수 없습니다 — 받는 부서 쪽, 접수 뒤에만.", "commission": brief}
    row = next((one for one in item.get("items") or [] if str(one.get("id")) == item_id), None)
    if row is None:
        return {
            "error": f"그런 항목이 없습니다: {item_id}",
            "items": [
                {"id": one.get("id"), "test_type": one.get("test_type_key"), "count": one.get("count")}
                for one in item.get("items") or []
            ],
        }
    resolved = await _resolve_run(ctx, test_run_id, write=True)
    if isinstance(resolved, dict):
        return resolved
    if dry_run:
        return {
            "dry_run": True,
            "commission": brief,
            "item": {
                "id": row.get("id"),
                "test_type": row.get("test_type_key"),
                "count": row.get("count"),
                "runs": [one.get("record_name") for one in row.get("runs") or []],
            },
            "will": f"{'떼기' if unlink else '붙이기'}: {resolved}",
            "candidates": [
                {"id": one.get("id"), "record_name": one.get("record_name"), "adopted": one.get("adopted")}
                for one in row.get("candidates") or []
            ],
            "hint": "확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    # 경로를 변수로 두지 않는다 — `test_mcp_writes_audited` 가 글자 그대로 읽어 감사를 대조한다.
    if unlink:
        done = await _send(
            ctx, "DELETE", f"/commissions/{commission_id}/items/{item_id}/runs/{resolved}"
        )
    else:
        done = await _send(
            ctx, "POST", f"/commissions/{commission_id}/items/{item_id}/runs", {"run_id": resolved}
        )
    if isinstance(done, dict) and "error" in done:
        return done
    return {"note": "떼었습니다." if unlink else "붙였습니다.", "commission": brief}


@mcp.tool()
async def list_recipes(ctx: Context, test_type: str | None = None) -> dict[str, Any]:
    """저장된 처리 레시피들 — **사람이 이미 합의해 둔 단계 묶음.**

    새로 지어내기 전에 여기부터 본다. 부서가 쓰는 레시피가 있으면 그것이 그 부서의
    합의이고, 다르게 돌린 결과는 견줄 수가 없다. **그 레시피로 돌린 결과 수**는
    `related(kind="recipe", id=<id>, relation="ran_with")` 의 `counts` — 시험마다 훑지 마라.
    """
    return _listed(await _get(ctx, "/processing/recipes", {"test_type": test_type}), "recipes")


def _thin(points: list[Any], limit: int) -> list[Any]:
    """점을 `limit` 개 안으로 솎는다 — 첫 점과 끝 점은 남긴다. 서버가 이미 모양을 지켜(LTTB)
    600점으로 줄인 것이라 고르게 솎아도 꺾이는 자리가 크게 안 사라진다."""
    if limit < 2 or len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    return [points[round(index * step)] for index in range(limit)]


def _thin_front(points: list[Any], cut: float | None, limit: int) -> list[Any]:
    """앞(변형률 `cut` 까지)에 점 예산의 **절반**을 쓰고 나머지를 뒤에 쓴다.

    탄성 구간은 곡선 전체의 1% 남짓이라 고르게 솎으면 서너 점만 남는다 — E 를 보라는 도구가
    정작 탄성 구간을 성기게 줬다(2026-10-03 AI 점검: 80점 중 탄성 구간 3점이라 AI 가 600점으로
    다시 불러야 했다).
    """
    if cut is None or len(points) <= limit:
        return _thin(points, limit)
    front = [one for one in points if one[0] <= cut]
    back = [one for one in points if one[0] > cut]
    half = max(2, limit // 2)
    return _thin(front, half) + _thin(back, max(2, limit - half))


@mcp.tool()
async def list_processing_results(ctx: Context, test_run_id: str) -> dict[str, Any]:
    """시험 하나의 **처리 결과 전부** — 채택된 것과 아직 채택 안 된 시도까지(화면의 「결과」 탭).

    `get_test_run` 은 채택된 결과의 값만 준다. 채택 전에 시도들을 견주거나 어느 결과의 곡선을
    볼지 고르려면 여기서 `id` 를 얻어 `get_result_curve` 로 간다. 값은 SI 다(`unit`).

    `stale` 이 참이면 그 결과를 만든 뒤 원본 · 시편 값이 바뀌었다 — 다시 처리할 후보다.
    `has_true_stress` 가 거짓이면 진응력 · 진소성변형률 단계가 없어 그 결과로는 카드를 못 짓는다.
    채택은 `adopt_results` 로 한다 — 어느 결과를 공식으로 삼을지는 **사람에게 견준 것을 보이고
    확인받은 뒤에**(ADR 0061). 채택된 값이 재료의 통계 · 카드로 간다.
    """
    resolved = await _resolve_run(ctx, test_run_id)
    if isinstance(resolved, dict):
        return resolved
    results = await _get(ctx, "/processing/results", {"test_run_id": resolved})
    if isinstance(results, dict):
        return results  # 오류 봉투
    rows = [
        {
            "id": one.get("id"),
            "adopted": bool(one.get("is_adopted")),
            "stale": bool(one.get("stale")),
            "created_at": one.get("created_at"),
            "recipe": one.get("recipe_label"),
            "steps": [stage.get("label") for stage in one.get("stages") or []],
            "row_count": one.get("row_count"),
            "has_true_stress": "stress_true" in (one.get("columns") or []),
            "values": [
                {
                    "key": value.get("key"),
                    "label": value.get("label"),
                    "value": value.get("value"),
                    "unit": value.get("si_unit"),
                }
                for value in one.get("scalars") or []
            ],
            # 사람이 확인할 것(시험 점검 · 단계 경고) — 채택할 때 확인을 받는다(2026-11-14).
            **({"warnings": _warning_lines(one)} if one.get("warnings") else {}),
        }
        for one in results or []
    ]
    return {
        "test_run_id": resolved,
        "count": len(rows),
        "results": rows,
        "note": "곡선은 get_result_curve(result_id) 로 본다. 채택은 adopt_results 로 — "
        "미리보기를 사람에게 보이고 확인받은 뒤에.",
    }


def _warning_lines(result: dict[str, Any]) -> list[str]:
    """처리 결과의 경고를 한 줄씩 — 「어디서: 무엇」."""
    return [
        f"{one.get('label') or ''}: {one.get('message') or ''}".strip(": ")
        for one in result.get("warnings") or []
        if isinstance(one, dict)
    ]


#: 한 번에 채택을 바꾸는 시험 수. 서버 상한(200)보다 작게 — 미리보기가 시험마다 한 번씩 읽는다.
ADOPT_MAX = 50


@mcp.tool()
async def adopt_results(
    ctx: Context,
    items: list[dict[str, Any]],
    dry_run: bool = True,
    confirm_warnings: bool = False,
) -> dict[str, Any]:
    """처리 결과를 **채택**한다 — 시험마다 어느 결과를 그 시험의 값으로 삼을지.

    `items`: [{"test_run_id", "result_id"}] — `result_id` 가 null 이면 채택을 거둔다. 최대 50건.
    고르기 전에 `list_processing_results` · `get_result_curve` 로 견주고, `stale` 은 고르지 않는다.
    기본이 미리보기(시험마다 `current` → `next` 와 값) — **사람에게 보이고 「그대로」 를 들은 뒤**
    `dry_run=False`. 채택된 값이 통계 · 카드 · 덱으로 간다. 되돌리기: 줄마다 온
    `previous_adopted_id` 를 다시 보낸다. 막힌 줄만 `error` 가 온다(권한은 서버가 판정).

    **경고(`warnings`)가 있는 줄은 서버가 확인 없이는 막는다** — 경고 문장을 그대로 사람에게
    옮기고, 사람이 그래도 채택한다고 했을 때만 `confirm_warnings=True`. 스스로 켜지 마라.
    """
    if not items:
        return {"error": "items 가 비어 있습니다."}
    if len(items) > ADOPT_MAX:
        return {"error": f"한 번에 {ADOPT_MAX}건까지입니다 — 나눠서 부르세요.", "asked": len(items)}
    plan: list[dict[str, Any]] = []
    payload: list[dict[str, Any]] = []
    for one in items:
        asked_run = str(one.get("test_run_id") or "")
        result_id = one.get("result_id")
        resolved = await _resolve_run(ctx, asked_run, write=True)
        if isinstance(resolved, dict):
            # 후보도 함께 — 되묻는 줄에서 후보를 버리면 고를 근거가 사라진다.
            plan.append(
                {"test_run_id": asked_run, "error": resolved.get("error")}
                | ({"candidates": resolved["candidates"]} if resolved.get("candidates") else {})
            )
            continue
        payload.append({"test_run_id": resolved, "result_id": result_id})
        if not dry_run:
            continue
        run = await _get(ctx, f"/test-runs/{resolved}")
        results = await _get(ctx, "/processing/results", {"test_run_id": resolved})
        if isinstance(run, dict) and "error" in run:
            plan.append({"test_run_id": resolved, "error": run["error"]})
            continue
        if isinstance(results, dict) and "error" in results:
            # 결과를 못 읽었는데 「이 시험의 것이 아니다」 로 답하지 않는다.
            plan.append(
                {"test_run_id": resolved, "error": f"처리 결과를 읽지 못했습니다 — {results['error']}"}
            )
            continue
        listed = results if isinstance(results, list) else []
        chosen = next((r for r in listed if str(r.get("id")) == str(result_id)), None)
        row: dict[str, Any] = {
            "test_run_id": resolved,
            "record_name": run.get("record_name"),
            "current": run.get("adopted_result_id"),
            "next": result_id,
        }
        if run.get("hold_reason") and result_id is not None:
            # 보류는 확인으로도 못 넘는다(VOC 60) — 자료 관리자가 풀어야 한다.
            row["error"] = f"물성 사용 보류 중입니다 — {run['hold_reason']}. 채택할 수 없습니다."
        if result_id is not None and chosen is None:
            row["error"] = "그 결과는 이 시험의 것이 아닙니다 — list_processing_results 로 id 를 확인하세요."
        elif chosen is not None:
            row["stale"] = bool(chosen.get("stale"))
            row["values"] = [
                {"key": v.get("key"), "value": v.get("value"), "unit": v.get("si_unit")}
                for v in chosen.get("scalars") or []
            ]
            if chosen.get("warnings"):
                row["warnings"] = _warning_lines(chosen)
        plan.append(row)
    if dry_run:
        warned = sum(1 for row in plan if row.get("warnings"))
        return {
            "dry_run": True,
            "plan": plan,
            "note": "이 표를 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. "
            "result_id 가 null 인 줄은 채택을 거둡니다."
            + (
                f" 경고가 있는 줄 {warned}건 — 경고를 그대로 보이고, 사람이 그래도 채택한다고 하면 "
                "confirm_warnings=True 로 부르세요(안 주면 그 줄은 막힙니다)."
                if warned
                else ""
            ),
        }
    if not payload:
        return {"error": "채택할 시험을 하나도 못 찾았습니다.", "plan": plan}
    done = await _send(
        ctx,
        "POST",
        "/processing/adopt-many",
        {"items": payload, "confirm_warnings": bool(confirm_warnings)},
    )
    if isinstance(done, dict) and "error" in done:
        return done
    return {
        **done,
        **({"unresolved": plan} if plan else {}),
        "note": "되돌리려면 줄마다 온 previous_adopted_id 를 result_id 로 다시 보내세요.",
    }


@mcp.tool()
async def get_result_curve(
    ctx: Context,
    result_id: str,
    x: str | None = None,
    y: str | None = None,
    max_points: int = 80,
) -> dict[str, Any]:
    """저장된 처리 결과의 곡선 — **채택하기 전에 「E 를 제대로 잡았나」 를 보는 자리**(ADR 0053).

    기본 축은 공칭 응력-변형률이다. 그 축이면 결과 곡선 곁에 셋이 함께 온다.

        context       자르기 전 공칭 곡선 — 탄성 구간부터. 진응력 단계가 항복 앞의 점을 모든
                      열에서 버려, 결과 곡선(points)은 항복점부터 시작한다
        guides        탄성 직선(elastic, σ = Eε + 절편)과 오프셋 선(offset, σ = E(ε - 오프셋)) —
                      그 값을 잰 단계가 쓴 선 그대로
        yield_point   오프셋 선과 곡선의 교점 — 항복강도

    **전부 SI 다** — 변형률은 1(0.002 가 0.2%), 응력은 Pa. 사람에게 말할 때는 MPa · % 로 옮긴다.

    ## 읽는 법

    - 탄성 직선이 앞쪽 곡선의 첫 직선 구간에 겹치지 않으면 E 가 의심스럽다 — 고치지 말고 사람에게
      말한다(처리 탭에서 탄성 구간을 다시 고르는 것은 사람의 판단이다).
    - `context.recomputed` 가 참이면 그 앞쪽 곡선은 저장된 것이 아니라, 이 기능 전에 저장한 결과라
      단계를 **지금 원본에 다시 돌린 참고**다. `context.note` 가 있으면 저장된 결과와 어긋난다 —
      그 사이 원본 · 시편 값 · 처리 방식이 바뀌었다.
    - `context_note` 는 앞쪽 곡선을 못 그린 이유다. `context` 가 없고 이유도 없으면 결과가 앞을
      잃지 않은 것이다 — `points` 가 곧 전체다.

    `x` · `y` 를 함께 주면 그 축으로 그린다(축 이름은 `columns`). 그 밖의 축에는 앞쪽 곡선 ·
    보조선이 없다. 점은 `max_points` 개 안으로 줄여 온다 — 앞쪽 곡선은 그 절반을 탄성 구간
    (항복 변형률의 1.5 배까지)에 쓴다.
    """
    if not _looks_like_uuid(result_id):
        return {
            "error": f"결과 id 가 아닙니다: {result_id}",
            "hint": "`list_processing_results(test_run_id)` 로 결과 id 를 먼저 얻으세요.",
        }
    params = {"x": x, "y": y} if x and y else None
    body = await _get(ctx, f"/processing/results/{result_id}/curve", params)
    if not isinstance(body, dict) or "error" in body:
        return body if isinstance(body, dict) else {"error": "곡선을 읽지 못했습니다."}
    limit = max(2, min(int(max_points), 600))
    units = body.get("units") or {}
    point = body.get("yield_point")
    elastic = next((one for one in body.get("guides") or [] if one.get("kind") == "elastic"), None)
    # 탄성 구간의 끝 — 항복 변형률의 1.5 배, 없으면 탄성 직선이 끝나는 곳.
    cut = 1.5 * point[0] if point else (elastic["points"][-1][0] if elastic else None)
    out: dict[str, Any] = {
        "result_id": body.get("result_id"),
        "x": body.get("x"),
        "y": body.get("y"),
        "units": {"x": units.get(body.get("x")), "y": units.get(body.get("y"))},
        "columns": body.get("columns"),
        "row_count": body.get("row_count"),
        "points": _thin(body.get("points") or [], limit),
    }
    context = body.get("context")
    if context:
        out["context"] = {
            **context,
            "points": _thin_front(context.get("points") or [], cut, limit),
        }
    if body.get("context_note"):
        out["context_note"] = body["context_note"]
    if body.get("guides"):
        out["guides"] = body["guides"]
    if point:
        out["yield_point"] = {"strain": point[0], "stress": point[1]}
    return out


@mcp.tool()
async def run_processing(
    ctx: Context,
    test_run_id: str,
    steps: list[dict[str, Any]] | None = None,
    recipe_key: str | None = None,
    source_curve_key: str | None = None,
    dry_run: bool = True,
    retry: bool = False,
    x: str | None = None,
    y: str | None = None,
    stage: int | None = None,
) -> dict[str, Any]:
    """시험 곡선에 처리를 돌린다. **기본은 저장하지 않는 미리보기다.**

    `steps` 를 직접 주거나 `recipe_key` 로 저장된 레시피를 쓴다. 저장하려면 사람에게 보이고
    확인받은 뒤 `dry_run=False` — 그때도 **채택은 안 한다**(어느 결과를 공식으로 삼을지는 사람이
    정한다, ADR 0007).

    ## 인자는 전부 SI 다 — 화면과 다르다

    화면은 변형률을 % 로, 응력을 MPa 로 보여 주고 서버로 보낼 때 환산한다. 여기는
    그 환산이 없다. 사람이 「0.2% 오프셋」 이라고 말하면 `offset_strain` 은 **0.002**
    이고, 「200 GPa」 는 `youngs_modulus` **2e11** 이다. `0.2` 를 넣으면 20% 오프셋
    항복강도가 조용히 나온다 — 서버는 그것을 틀렸다고 알 길이 없다. 각 인자의
    단위는 `list_processing_steps(step=…)` 의 `params[].unit` 이 말한다.

    ## 실패는 실패다 — **임계값을 우회하지 마라**

    「점이 5개 미만이라 값을 안 냈다」 · 「그 구간의 R² 가 낮아 직선이 아니다」 는
    **고장이 아니라 판단이다.** 실측(2026-08-29): 18점짜리 곡선에서 탄성계수가
    1.83 GPa 로 나온 적이 있다 — 강판이면 200 GPa 다. 그 뒤로 못 믿을 값은 아예
    안 낸다.

    구간을 넓히거나 단계를 빼서 **억지로 값을 뽑지 마라.** 그렇게 나온 숫자는
    통계·물성 카드·해석 덱까지 그대로 흘러가고, 그것이 우회로 나온 값이라는 사실은
    어디에도 안 남는다. 못 냈으면 **왜 못 냈는지 사람에게 옮겨라.**

    ## `retry=True` — 사람이 켤 때만

    켜면 실패한 단계의 **구간·창을 한 번씩 넓혀 다시 시도**한다. 사람이 화면에서
    하는 것과 같은 조정이고, **임계값(최소 점 수·R² 문턱)은 코드 상수라 못 바꾼다** —
    방어선 자체는 내려가지 않는다.

    무엇을 바꿔 봤는지는 결과의 `attempts` 에 전부 남고, 저장하면 그 기록이 결과에
    함께 저장된다. **자동으로 켜지 마라** — 사용자가 「되는 데까지 해 봐」 라고
    말했을 때만 켠다.

    ## 결과를 읽을 때

    `problem`(·`failures`)이 있으면 실패한 단계가 있다 — 값만 재는 단계(탄성계수 · 항복강도 ·
    인장강도)는 건너뛰고 계속, 곡선을 바꾸는 단계는 거기서 멈춘다. `dry_run=False` 면 나온 값을
    **부분 결과**로 저장하고 실패가 함께 남는다 — 무엇이 빠졌는지 사람에게 옮겨라. `notes`
    의 경고는 값은 나왔지만 사람이 봐야 한다는 뜻이다.

    ## 곡선을 보려면 `x` · `y`

    미리보기에만 쓴다. 열 이름(응답의 `columns`)을 둘 다 주면 그 곡선 점(`points`, 600점까지)이
    온다 — 비우면 점 없이 값만. `stage`(0부터)는 몇 번째 단계가 끝난 곡선인가(비우면 마지막).
    단계마다의 곡선(`stage_points`)은 그때 싣지 않는다 — 단계는 `stage` 로 하나씩 본다.
    """
    if not steps and not recipe_key:
        return {
            "error": (
                "`steps` 또는 `recipe_key` 중 하나는 있어야 합니다. "
                "`list_recipes` 로 부서가 쓰는 레시피부터 보세요."
            )
        }

    if recipe_key and not steps:
        recipes = await _get(ctx, "/processing/recipes")
        if isinstance(recipes, dict) and "error" in recipes:
            return recipes
        found = next((one for one in recipes if one.get("key") == recipe_key), None)
        if found is None:
            return {"error": f"'{recipe_key}' 레시피를 찾지 못했습니다."}
        steps = found.get("steps") or []

    body: dict[str, Any] = {
        "test_run_id": test_run_id,
        "steps": steps,
        "recipe_key": recipe_key,
        "source_curve_key": source_curve_key,
    }
    # 미리보기의 쿼리 — 안 준 것은 안 보낸다(`_send` 가 `None` 을 뺀다).
    view = {"x": x, "y": y, "stage": stage}
    attempts: list[dict[str, Any]] = []
    answer = await _send(ctx, "POST", "/processing/preview", body, params=view)
    attempts.append({"steps": steps, "problem": (answer or {}).get("problem")})

    if retry and isinstance(answer, dict) and answer.get("problem"):
        for widened in retry_plan.widen(steps or []):
            body["steps"] = widened
            answer = await _send(ctx, "POST", "/processing/preview", body, params=view)
            attempts.append({"steps": widened, "problem": (answer or {}).get("problem")})
            if not (isinstance(answer, dict) and answer.get("problem")):
                break

    if isinstance(answer, dict) and "error" in answer:
        return answer
    if not isinstance(answer, dict):
        return {"error": "처리 응답을 읽지 못했습니다."}

    answer = dict(answer)
    if x and y:
        # 단계마다 300점씩이라 그것만으로 대화가 찬다 — 고른 단계의 `points` 로 충분하다.
        answer.pop("stage_points", None)
    if len(attempts) > 1:
        answer["attempts"] = attempts
        answer["note"] = (
            f"{len(attempts)}번 시도했습니다 — 구간을 넓혀 가며 다시 돌렸습니다. "
            "**사람에게 그 사실을 말하세요.** 첫 시도로 안 된 곡선입니다."
        )

    # **다른 쓰기 도구처럼 `dry_run`**(2026-11-28 전반 점검) — 전에는 `save=False` 라 「dry_run 을
    # 받는 도구 = 쓰기」 규칙(확인 안내 · 미리보기 기본 검사)을 빠져나갔다.
    if dry_run:
        answer["dry_run"] = True
        answer.setdefault(
            "note",
            "저장하려면 사람에게 이 미리보기를 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. "
            "채택은 사람이 합니다.",
        )
        return answer
    if answer.get("problem") and not answer.get("scalars"):
        return {
            "error": f"나온 값이 없어 저장하지 않았습니다: {answer['problem']}",
            "attempts": attempts,
        }

    body["steps"] = attempts[-1]["steps"]
    saved = await _send(ctx, "POST", "/processing/results", body)
    if isinstance(saved, dict) and len(attempts) > 1:
        saved["attempts"] = attempts
    if isinstance(saved, dict) and saved.get("failures"):
        saved["note"] = (
            "부분 결과로 저장했습니다 — 실패한 단계(`failures`)의 값은 없습니다. 무엇이 왜 "
            "빠졌는지 사람에게 옮기세요. 채택은 사람이 합니다."
        )
    return saved


@mcp.tool()
async def save_recipe(
    ctx: Context,
    label: str,
    test_type: str,
    steps: list[dict[str, Any]],
    description: str | None = None,
    key: str | None = None,
    workspace: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """처리 레시피를 저장한다 — **부서가 함께 쓰는 단계 묶음이 된다.**

    **기본이 미리보기(dry_run=True)다.** 레시피는 한 사람의 설정이 아니라 그 부서의
    합의라, 만들기 전에 무엇이 저장될지 보여야 한다.

    토큰의 주인이 등록자가 되고, 등록 부서는 그 사람의 소속이다(ADR 0035 3단계). 부서
    사람이 함께 고치게 하려면 사용자가 화면의 「권한」 에서 부서에 편집을 준다.
    `workspace`(부서 slug)를 주면 그 부서로 등록한다(권한이 아니다). `key` 는 비우면 서버가
    짓는다(`rcp_…`, 전사에서 하나) — 같은 key 를 지켜야 할 때만 영문 소문자 · 숫자 · `_` 로.

    새로 짓기 전에 `list_recipes` 로 이미 있는 것을 본다 — 비슷한 것이 있으면 그것을
    쓰는 편이 낫다. 레시피가 갈리면 같은 시험의 결과를 서로 못 견준다.
    """
    body: dict[str, Any] = {
        "label": label,
        "test_type_key": test_type,
        "steps": steps,
        "description": description,
        "is_active": True,
    }
    if key:
        body["key"] = key
    # **안 줬으면 안 보낸다** — 서버는 「안 보낸 것」(= 내 소속)과 「비워 보낸 것」(= 부서 없이,
    # 자료 관리자만)을 가른다. `save_format_profile` 과 같은 규칙.
    if workspace:
        body["owner_workspace_slug"] = workspace
    if dry_run:
        return {
            "dry_run": True,
            "will_save": body,
            "note": "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    return await _send(ctx, "POST", "/processing/recipes", body)


@mcp.tool()
async def update_recipe(
    ctx: Context,
    key: str,
    label: str | None = None,
    description: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """레시피의 **이름 · 설명만** 고친다 — 단계 · 시험 종류 · 켜짐은 그대로다(화면의 연필 단추와 같다).

    `key` 는 레시피 키(`rcp_…`)이고, 이름을 줘도 하나로 정해지면 받아 준다. **안 준 칸은 그대로**
    둔다 — `label=None` 이면 이름을 안 바꾸고, `description=None` 이면 설명을 안 바꾼다. 설명을
    지우려면 `description=""` 를 준다(안 보낸 것과 비운 것을 가른다).

    **단계는 여기서 못 바꾼다.** 레시피는 부서의 합의라, 단계를 바꾸려면 사람이 처리 탭에서 곡선을
    보며 맞춘 뒤 새로 저장한다(`save_recipe`). 이미 이 레시피로 만든 결과는 그때의 이름을 그대로
    갖는다.

    고칠 수 있는 사람은 등록자 · 편집을 받은 부서 · 자료 관리자다 — 아니면 미리보기에서 막히고
    누구에게 물을지 온다. **기본이 미리보기(dry_run=True)다.**
    """
    if label is None and description is None:
        return {"error": "바꿀 것이 없습니다 — label 이나 description 을 주세요."}
    recipes = await _get(ctx, "/processing/recipes")
    if isinstance(recipes, dict):
        return recipes  # 오류 봉투
    rows = recipes or []
    found = next((one for one in rows if one.get("key") == key), None)
    if found is None:
        named = [one for one in rows if str(one.get("label", "")).strip() == key.strip()]
        if len(named) != 1:
            return {
                "error": f"'{key}' 레시피를 하나로 정하지 못했습니다.",
                "candidates": [
                    {"key": one.get("key"), "label": one.get("label")}
                    for one in (named or rows)[:10]
                ],
                "hint": "`list_recipes` 의 key 로 다시 부르세요.",
            }
        found = named[0]
    access = found.get("access") or {}
    if access.get("can_edit") is False:
        return {
            "error": "이 레시피를 고칠 수 없습니다.",
            "reason": access.get("reason"),
            "registrant": access.get("registrant"),
            "edit_workspace": access.get("edit_workspace"),
        }
    new_label = found.get("label") if label is None else label.strip()
    if not new_label:
        return {"error": "이름을 비울 수 없습니다."}
    new_description = (
        found.get("description") if description is None else (description.strip() or None)
    )
    before = {"label": found.get("label"), "description": found.get("description")}
    after = {"label": new_label, "description": new_description}
    if before == after:
        return {"error": "지금과 같습니다 — 바뀐 것이 없습니다.", "recipe": before}
    body = {
        **after,
        "test_type_key": found.get("test_type_key"),
        "steps": found.get("steps") or [],
        "is_active": found.get("is_active", True),
        # 열었을 때의 판 — 그사이 남이 고쳤으면 서버가 409 로 막는다(ADR 0015).
        "expected_revision": found.get("revision"),
    }
    if dry_run:
        return {
            "dry_run": True,
            "key": found.get("key"),
            "before": before,
            "after": after,
            "note": "단계는 그대로입니다. 사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요.",
        }
    return await _send(ctx, "PUT", f"/processing/recipes/{found.get('key')}", body)


@mcp.tool()
async def get_parameter_sets(ctx: Context, material_id: str) -> dict[str, Any]:
    """**이 재료가 가진 모델 파라미터 벌들** — Anand·Prony·Ogden 같은 것.

    여럿이 한 벌이어야 뜻이 있는 값이다(ADR 0029). `A` 만 떼어 보면 모델이 못 쓴다.

    ## 단위가 항마다 다르다

    한 벌 안에서 `1`·`1/s`·`MPa`·`K` 가 섞인다. **이 값들은 SI 가 아니라 그 항의
    원래 단위**이므로, 사람에게 옮길 때 단위를 반드시 함께 적어라 — 환산하지 마라.

    `source_ref` 가 어느 논문·자료의 벌인지 가리킨다. 같은 재료에 벌이 여럿이면
    **논문마다 값이 다르다는 뜻**이지 하나가 틀린 것이 아니다.
    """
    return _listed(await _get(ctx, f"/materials/{material_id}/parameter-sets"), "sets")


@mcp.tool()
async def get_catalog_parameter_sets(ctx: Context, catalog_material_id: str) -> dict[str, Any]:
    """문헌 재료가 가진 **모델 파라미터 벌들** — 사내로 받아 갈 후보.

    값 표(`get_catalog_material`)에는 이것들이 낱개로 흩어져 있다 — 「Anand 점소성
    상수」 라는 같은 이름이 아홉 번 선다. 여기서는 한 벌씩 묶어 준다.

    받아 가려면 `adopt_parameter_set` 를 쓴다.
    """
    return _listed(
        await _get(ctx, f"/catalog/materials/{catalog_material_id}/parameter-sets"), "sets"
    )


@mcp.tool()
async def adopt_parameter_set(
    ctx: Context,
    material_id: str,
    catalog_material_id: str,
    property_key: str,
    model: str = "",
    set_id: str = "",
    variant: str = "",
    notes: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """문헌의 파라미터 한 벌을 **사내 재료로 받아 온다.**

    **기본이 미리보기(dry_run=True)다** — 무엇이 담길지 먼저 보이고, 사람이 확인한
    뒤에 `dry_run=False` 로 다시 부른다.

    ## 한 벌이 통째로 간다

    `A` 만 골라 담을 수 없다. 모델이 9개를 함께 기대하기 때문이다.

    ## 벌이 여럿이면 골라야 한다

    같은 문헌 재료에 논문이 여럿이면 `model`·`set_id` 로 하나를 고른다 — 안 고르면
    서버가 목록과 함께 거절한다. **임의로 고르지 마라**: 논문이 다르면 값이 다르고,
    어느 쪽이 맞는지는 쓰는 사람의 판단이다.

    ## `variant` — 같은 벌 이름 아래 여러 벌

    출처 하나가 **온도별·계열별·노화 시간별**로 여러 벌을 한 `set_id` 에 담는 일이
    흔하다(실측 2026-09-10: NBR 씰 고무는 노화 8조건이 한 이름 아래 있었다). 그런
    벌은 조건으로 갈라 내고 `variant` 로 구별한다 — `temperature_c=200` 처럼.
    목록이 주는 값을 **그대로** 넘겨라. **어느 온도·어느 계열인지는 사용자에게
    물어라** — 200℃ 상수로 상온 해석을 돌리면 그 결과는 조용히 틀린다.

    담긴 값은 그 재료의 물성 탭에 서고, 카드를 만들 때 인용할 수 있다.

    `notes` 는 그 벌에 남길 메모 — 안 주면 다시 받을 때 있던 메모를 그대로 두고, `""` 면 지운다.
    """
    sets = await _get(ctx, f"/catalog/materials/{catalog_material_id}/parameter-sets")
    if isinstance(sets, dict) and "error" in sets:
        return sets

    candidates = [
        one
        for one in sets
        if one.get("property_key") == property_key
        and (not model or one.get("model") == model)
        and (not set_id or one.get("set_id") == set_id)
        and (not variant or one.get("variant") == variant)
    ]
    if not candidates:
        return {
            "error": (
                f"'{property_key}' 의 파라미터 벌을 그 문헌 재료에서 찾지 못했습니다. "
                "`get_catalog_parameter_sets` 로 무엇이 있는지 먼저 보세요."
            )
        }
    if len(candidates) > 1:
        return {
            "ambiguous": True,
            "candidates": [
                {
                    "model": one.get("model"),
                    "set_id": one.get("set_id"),
                    "variant": one.get("variant"),
                    "quality_tier": one.get("quality_tier"),
                    "source": one.get("source_detail"),
                    "terms": [term.get("term") for term in one.get("terms") or []],
                }
                for one in candidates
            ],
            "note": (
                "벌이 여럿입니다 — `model`·`set_id`·`variant` 로 하나를 고르세요. "
                "논문이 다르면 값이 다르고, `variant` 가 다르면 **조건이 다릅니다**"
                "(온도·계열·노화). 어느 쪽인지 사용자에게 물어보세요."
            ),
        }

    chosen = candidates[0]
    if dry_run:
        return {
            "dry_run": True,
            "will_adopt": {
                "label": chosen.get("label"),
                "model": chosen.get("model"),
                "set_id": chosen.get("set_id"),
                "variant": chosen.get("variant"),
                "quality_tier": chosen.get("quality_tier"),
                "source": chosen.get("source_detail"),
                "terms": chosen.get("terms"),
                **({"notes": notes} if notes is not None else {}),
            },
            "note": (
                "사람에게 보이고 확인받은 뒤 dry_run=False 로 다시 부르세요. 같은 벌이 이미 "
                "있으면 갱신됩니다. 단위는 환산하지 않고 그대로 담깁니다."
            ),
        }

    body: dict[str, Any] = {
        "property_key": property_key,
        "catalog_material_id": catalog_material_id,
        "model": chosen.get("model") or "",
        "set_id": chosen.get("set_id") or "",
        "variant": chosen.get("variant") or "",
    }
    # **안 보낸 것과 비운 것을 가른다** — 서버는 `None` 이면 있던 메모를 두고 `""` 면 지운다.
    if notes is not None:
        body["notes"] = notes
    return await _send(ctx, "POST", f"/materials/{material_id}/parameter-sets", body)


@mcp.tool()
async def get_handbook_section(ctx: Context, section_id: str) -> dict[str, Any]:
    """**핸드북 절 하나를 펼쳐 읽는다.**

    `search_all` 이 절을 찾아 주지만 제목까지만 온다 — 본문을 읽으려면 여기다.
    찾은 결과의 `id` 를 그대로 넣는다(`kind` 가 `guide_section` 인 것).

    ## 규약이 여기 산다

    단위 규칙·시험 절차·판정 기준처럼 **사람이 합의해 적어 둔 것**이 핸드북이다.
    값을 계산해서 답하기 전에, 그 물성에 대한 절이 있는지 먼저 보는 편이 낫다 —
    거기 적힌 절차와 다르게 답하면 그것은 틀린 답이다.

    본문에 그림·표가 있으면 글로만 온다. 그림이 중요한 절은 화면에서 보라고 말해라.
    """
    return await _get(ctx, f"/guide/sections/{section_id}")


@mcp.tool()
async def search_all(
    ctx: Context,
    q: str,
    mode: str = "contains",
    kind: str | None = None,
) -> dict[str, Any]:
    """**한 칸으로 무엇이든 찾는다** — 이름·번호를 아는 게 없을 때 첫 손잡이.

    재료·시료·시편·시험·장비·문헌 물성·핸드북까지 한 번에 본다. 어느 종류인지
    모른 채 물어도 된다 — 그게 이 도구의 목적이다.

    ## 방식 셋

        exact      정확히 그 이름. 번호·코드를 알 때
        contains   그 말이 들어간 것 (기본)
        similar    오타·표기 흔들림 + **뜻이 가까운 것**

    `similar` 는 의미 검색이 켜져 있으면 뜻까지 본다 — 응답의 `meaning` 이 그것을
    말한다. **거짓이면 글자만 본 것이다**: 못 찾았을 때 「그런 자료가 없다」 고
    단정하지 말고, 뜻 검색이 꺼져 있었다고 함께 말해라.

    ## 결과를 읽을 때

    `matched` 가 왜 걸렸는지다 — `exact` · `prefix` · `contains` · `similar`(글자가
    비슷) · `meaning`(뜻이 가까움) · `both`. **`meaning` 으로만 걸린 것은 낱말이
    하나도 안 겹친다** — 사람에게 옮길 때 그 점을 밝혀라.

    `kind` 로 한 종류만 좁히면 더 많이 준다. 종류 목록은 `get_ontology` 에 있고,
    거기서 나온 `id` 로 `related`·`find_path` 를 이어 부를 수 있다.
    """
    return await _get(ctx, "/search", {"q": q, "mode": mode, "kind": kind})


#: **어느 도구가 그 종류의 손잡이를 주나.** 지도가 「무엇이 이어져 있나」 만
#: 말하고 「어디서 시작하나」 를 안 말하면, AI 는 검색어를 바꿔 가며 훑는다 —
#: 실측(2026-09-10)으로 한 물음에 도구를 37번 부른 세션이 그랬다.
#:
#: 여기 적는 것은 **더 나은 들머리가 있는 종류만**이다. 전부에 `search_all` 이
#: 듣기 때문에 다 적으면 같은 말이 열일곱 번 실린다.
#:
#: 이름이 썩지 않는지는 `tests/architecture/test_mcp_tools.py` 가 검사한다 —
#: 여기 적힌 종류가 온톨로지에 실제로 있는지 맞대 본다.
#:
#: **인자 · 출력 이름은 그 도구의 것 그대로 적는다**(2026-10-04). 전에는 `search_materials(q=…)
#: → items[].id` 였는데 인자는 `query`, 출력은 `materials` 다. mcp 2.x 는 모르는 인자를 말없이
#: 버리므로 AI 는 거르지 않은 목록을 받고 「찾았다」 고 여겼다. 위 검사는 도구 이름만 본다.
_ENTRY: dict[str, str] = {
    "material": "search_materials(query=…) → materials[].id",
    "catalog_material": "search_catalog(query=…) → materials[].id",
    "property": "resolve_property(name=…) → candidates[].key. **UUID 가 아니라 이 문자열이다**",
    "property_card": "list_cards(material_id=…) → cards[].id. `blocks` 에 담긴 갈래가 보인다",
    "test_run": "list_test_runs(material_id=…) → runs[].id",
    "recipe": "list_recipes() → recipes[].id · 그 마디에서 `ran_with` 역방향이 「이 레시피로 돌린 결과」",
    "commission": 'search_all(q=제목, kind="commission") → 그 마디에서 `item_of` 역방향 → 항목 → '
    "`requested_by` 역방향 → 시험",
    "formula": 'search_all(q=식 이름, kind="formula") → 그 마디에서 `computed_by` 역방향이 '
    "「이 식으로 계산한 결과」",
    "parameter_set": "get_parameter_sets(material_id=…)(사내) · "
    "get_catalog_parameter_sets(catalog_material_id=…)(문헌)",
    "instrument": "how_to_measure(property_key=…) → 그 물성을 재는 장비들",
    "source": 'search_all(q=논문 제목, kind="source", mode="similar") → 그 마디에서 `cited_by`',
    "guide_section": "search_all(q=…) 로 찾아 get_handbook_section(section_id=…) 로 읽는다",
}

#: 적힌 들머리가 없는 종류. **없는 것이 아니라 이름으로 집는 것이다.**
_ANY_ENTRY = 'search_all(q=이름, kind="…") → groups[].hits[].id'

#: 물음 → 도구 차례. **여기 있는 물음은 헤매지 말고 그대로 따라가라.**
_RECIPES: list[dict[str, str]] = [
    {
        "question": "이 논문에서 온 값이 어느 재료들에 쓰였나",
        "steps": 'search_all(q=제목, kind="source", mode="similar") → '
        'related(kind="source", id=…, relation="cited_by")',
        "note": "출처가 마디라서 한 홉이다. 값을 하나씩 뒤지지 마라.",
    },
    {
        "question": "이 재료로 이 솔버 형식(MAT_024·Abaqus…)이 나오나 / 안 나오면 왜 · 어디서 채우나",
        "steps": "deck_readiness(material_id) → formats[].ready 면 build_deck(rows=[{mid, "
        "material_id}], format=…) · 아니면 formats[].missing[].tests / .catalog / "
        ".declarable_values 를 사람에게",
        "note": "카드를 열어 available_formats 를 보지 마라 — 준비도가 형식마다 한 번에 답한다. "
        "지도의 deck_requirements 가 그 규칙(형식→블록, 블록→시험·문헌)이다.",
    },
    {
        "question": "이 재료에 어떤 물성이 어떤 조건에 있나 / 무엇이 비었나",
        "steps": "property_coverage(material_id) → 물성마다 entries 의 origin·tier·conditions 를 "
        "사람 말로 · 비었으면 deck_readiness / measurement_gaps",
        "note": "값을 찾는 것이 아니라 재료 하나의 지도다. 반대 방향(값→재료)은 find_by_property.",
    },
    {
        "question": "점탄성·Prony·경화식 같은 갈래가 카드에 있나",
        "steps": "list_card_blocks() → list_cards() 의 `blocks` → get_card(card_id)",
        "note": "문헌 쪽은 블록이 아니라 파라미터 벌이다 — get_catalog_parameter_sets.",
    },
    {
        "question": "이 물성을 무엇으로 재나 / 우리가 그 장비를 갖고 있나",
        "steps": "resolve_property(name) → how_to_measure(property_key)",
        "note": "우리 장비는 응답의 `owned` 가 TestScope 에 물은 답이다 — state 가 none 일 때만 "
        "「없다」, unlinked · off · error 는 「모른다」 고 말한다.",
    },
    {
        "question": "이 측정 의뢰에서 나온 시험·값은 어디까지 됐나",
        "steps": 'search_all(q=의뢰 제목, kind="commission") → related(kind="commission", id=…) '
        '→ 항목마다 related(kind="commission_item", id=…, relation="requested_by") → '
        'related(kind="test_run", id=…, relation="processed_from")',
        "note": "의뢰 → 항목 → 시험 → 처리 결과 → 카드. 낸 것은 전원이 본다(작성 중만 낸 "
        "사람의 것) — 404 면 지워졌거나 작성 중이다.",
    },
    {
        "question": "이 값은 어느 계산식으로 나왔나 / 이 식으로 계산한 결과들",
        "steps": 'related(kind="processing_result", id=…, relation="computed_by") · '
        '거꾸로는 related(kind="formula", id=…, relation="computed_by")',
        "note": "측정이면 시험으로, 문헌이면 출처로, 계산이면 식으로 — 셋 다 `related` 한 번이다. "
        "식이 그 뒤 고쳐졌어도 결과는 옛 판으로 났다(stages 의 version).",
    },
    {
        "question": "이 레시피로 돌린 결과들 / 이 결과는 어느 레시피로 돌렸나",
        "steps": 'list_recipes() → related(kind="recipe", id=…, relation="ran_with")',
        "note": "결과는 단계 스냅샷을 따로 들고 있다 — 레시피가 그 뒤 바뀌었어도 이 관계는 "
        "「그때 무엇으로 돌렸나」 다.",
    },
    {
        "question": "이 시험 값이 어느 재료에서 나왔나",
        "steps": 'find_path(from_kind="test_run", from_id=…, to_kind="material", to_id=…)',
        "note": "tested → part_of → derived_from 사슬로 돌아온다.",
    },
    {
        "question": "새 재료(또는 로트·시편)를 등록해 달라",
        "steps": "search_materials(query=…) 로 없는 것을 확인 → create_material(dry_run) → "
        "create_sample(dry_run) → create_specimen(dry_run) → 사람이 보고 나서 dry_run=False",
        "note": "미리보기의 `similar`·`same_lot` 을 사람에게 그대로 보여라 — 같은 실물이 두 줄 "
        "되는 것이 이 층의 사고다. 기준정보에 없는 Grade·업체·규격은 도구가 막고 후보를 준다: "
        "**새 낱말은 사람이 세운다**(ADR 0032).",
    },
]


@mcp.tool()
async def get_ontology(ctx: Context) -> dict[str, Any]:
    """**이 시스템의 지도** — 무엇이 있고 무엇이 무엇과 이어지나.

    길을 찾기 전에 여기부터 봐라. 사람은 화면에서 링크를 눌러 다니지만 너에게는
    링크가 없다 — 이 응답이 지도의 전부다.

    ## 읽는 법

        kinds       마디 종류. `material`·`property`·`instrument` …
        conditions  표준 시험 조건 — 값 검색의 `condition=` 에 쓰는 키와 단위. **마디가
                    아니다** — 값의 한정자라 관계로 걷지 않고 `find_by_property` 로 거른다
        deck_requirements  형식→필요한 블록 · 블록→내는 시험 · 블록→채우는 문헌 물성
        relations   사이. `src` 에서 `dst` 로 `label` 을 읽는다

    `source` 는 그 관계가 DB 어디에 실려 있나다(`fk:…` · `table:…`). **답에 옮길
    필요는 없다** — 네가 「이 길이 진짜 있나」 를 판단할 근거다.

    이 지도의 종류·관계 이름을 그대로 `related` 와 `find_path` 에 넣어라. 지도에
    없는 이름을 지어내면 422 로 돌아온다.

    ## 들머리 — **마디를 못 집으면 관계는 소용없다**

    종류마다 `entry` 가 붙어 온다. **그 종류의 손잡이를 어느 도구가 주나**다.
    관계를 아무리 잘 읽어도 출발 `id` 가 없으면 한 걸음도 못 뗀다.

    `id_kind` 도 함께 온다 — `property` 만 문자열 키이고 나머지는 UUID 다.

    `recipes` 는 **물음에서 도구 차례로** 가는 길이다. 여기 있는 물음이면 그대로
    따라가라 — 검색어를 바꿔 가며 훑는 것보다 훨씬 짧다.
    """
    got = await _get(ctx, "/ontology")
    if not isinstance(got, dict) or "error" in got:
        return got if isinstance(got, dict) else {"error": "온톨로지를 못 읽었다"}
    for one in got.get("kinds") or []:
        if isinstance(one, dict):
            one["entry"] = _ENTRY.get(str(one.get("slug")), _ANY_ENTRY)
    got["recipes"] = _RECIPES
    got["note"] = (
        "`entry` 는 그 종류의 `id` 를 어느 도구가 주나다. "
        "적힌 것이 없으면 `search_all(q, kind=…)` 로 이름을 쳐서 집는다."
    )
    return got


@mcp.tool()
async def related(
    ctx: Context,
    kind: str,
    id: str,
    relation: str | None = None,
    direction: str = "both",
    depth: int = 1,
) -> dict[str, Any]:
    """**이 마디 옆에 무엇이 있나** — 관계 이름과 함께 온다.

    `kind` 와 `id` 는 `get_ontology` 의 종류와 그 마디의 식별자다. **`property`
    만 식별자가 문자열 키**다(`mechanical.yield_strength`) — `resolve_property`
    가 돌려주는 `key` 를 그대로 쓴다.

    ## `counts` 를 먼저 봐라

    관계별 이웃 수가 함께 온다. **0인 관계는 안 실린다** — 거기 없는 관계로 더
    파고들지 마라. 없는 것을 「없다」 고 답하는 편이 낫다.

    ## 깊이

    `depth=1` 이 기본이고 3까지다. 넓히기 전에 `counts` 로 크기를 가늠해라 —
    `truncated` 가 참이면 상한에서 잘린 것이고, 그때 답에 「일부만 봤다」 를
    밝혀라.

    ## 안 보이는 것은 안 온다

    자료·정의·측정 의뢰는 전원이 본다(ADR 0035) — 길이 끊겼으면 **지워졌거나 없는
    것**이다. 예외는 작성 중인 의뢰 하나다(낸 사람만 본다).
    """
    return await _get(
        ctx,
        "/ontology/related",
        {
            "kind": kind,
            "id": id,
            "relation": relation,
            "direction": direction,
            "depth": 1 if depth < 1 else (3 if depth > 3 else depth),
        },
    )


@mcp.tool()
async def find_path(
    ctx: Context,
    from_kind: str,
    from_id: str,
    to_kind: str,
    to_id: str,
    max_depth: int = 4,
) -> dict[str, Any]:
    """**이 둘이 어떻게 이어지나** — 「이 값이 어느 재료에서 나왔나」.

    사슬을 모를 때 쓴다. 가장 짧은 길 하나가 `steps` 로 온다:

        tested → part_of → derived_from        시험 → 시편 → 시료 → 재료

    `found` 가 거짓이면 **길이 없는 것이다.** 지어내지 마라 — 양끝이 실제로 안
    이어져 있거나, 가운데 마디가 지워졌다(작성 중인 측정 의뢰만은 낸 사람이 본다).
    `note` 에 그렇게 적혀 온다.
    """
    return await _get(
        ctx,
        "/ontology/path",
        {
            "from_kind": from_kind,
            "from_id": from_id,
            "to_kind": to_kind,
            "to_id": to_id,
            "max_depth": 1 if max_depth < 1 else (6 if max_depth > 6 else max_depth),
        },
    )


@mcp.resource("matnexus://guide", mime_type="text/markdown")
def guide_resource() -> str:
    """MatNexus 사용 규약 — 단위·값의 무게·층·흐름."""
    try:
        return GUIDE_PATH.read_text(encoding="utf-8")
    except OSError as failed:
        return f"안내 문서를 읽지 못했습니다: {failed}"


@mcp.tool()
async def get_taxonomy(ctx: Context) -> str:
    """재료 분류 체계와 **지금 DB 의 분포** — 무엇으로 좁힐 수 있는지 안다.

    라이브다. 화면의 필터가 쓰는 것과 같은 값이라, 여기 없는 분류로 좁히면
    아무것도 안 나온다.

    **리소스가 아니라 도구인 이유**(실측 2026-09-06): MCP 2.x 는 URI 템플릿이
    없는 정적 리소스에 Context 를 주입하지 않는다 — 그러면 호출자의 토큰을 못
    날라 401 이 된다. 분포는 로그인해야 보이는 자료라 도구여야 한다.
    """
    data = await _get(ctx, "/catalog/summary")
    if "error" in data:
        return data["error"]
    lines = ["# 재료 분류와 분포", "", "## 문헌 카탈로그", ""]
    for name, rows in (
        ("분류(category)", data.get("categories") or {}),
        ("계통(subsystem)", data.get("subsystems") or {}),
        ("물성 도메인", data.get("domains") or {}),
    ):
        lines.append(f"### {name}")
        for key, count in sorted(rows.items(), key=lambda one: -one[1])[:12]:
            lines.append(f"- {key or '(미분류)'}: {count}")
        lines.append("")
    tiers = data.get("tiers") or {}
    if tiers:
        lines += ["### 품질 등급 분포", ""]
        for key in sorted(tiers):
            lines.append(f"- tier {key}: {tiers[key]}")
        lines.append("")
        lines.append("tier 4 는 계산·추정·가정이다 — 실측처럼 옮기지 않는다.")
    return "\n".join(lines)


# ── 프롬프트 (MaterialTwin 에서 — 「무엇부터 물어야 하나」) ────────────────────


@mcp.prompt()
def pick_material(requirement: str) -> str:
    """요구조건에 맞는 재료 고르기 — 후보 찾기부터 근거 확인까지."""
    return (
        f"요구조건: {requirement}\n\n"
        "다음 차례로 진행하세요.\n"
        "1. get_guide() 로 값의 무게 규약(origin·tier·caveat)을 먼저 확인합니다.\n"
        "2. 사내에 이미 있는지 봅니다 — search_materials 로 찾고, 있으면\n"
        "   get_material 로 선언 물성과 카드를 확인합니다. **실측이 있으면\n"
        "   실측이 먼저입니다.**\n"
        "3. 없거나 모자라면 search_catalog 로 문헌 후보를 찾고,\n"
        "   compare_catalog_materials 로 나란히 견줍니다.\n"
        "4. 고른 값의 quality_tier 와 출처를 **반드시 함께** 보고합니다 —\n"
        "   tier 4 는 추정이고, 그 사실을 빼고 말하면 그 값으로 해석이 돌아갑니다.\n"
        "5. 그 물성을 직접 재야 한다면 how_to_measure 로 장비 보유 여부를 봅니다."
    )


@mcp.prompt()
def build_deck_for_bom(bom: str) -> str:
    """부품표로 해석용 덱 만들기 — 매칭부터 단위계까지."""
    return (
        f"부품표:\n{bom}\n\n"
        "다음 차례로 진행하세요.\n"
        "1. match_bom 으로 문헌 후보를 봅니다. **후보가 애매하면 임의로 고르지\n"
        "   말고 사람에게 확인합니다.**\n"
        "2. 사내 실측 카드가 있는 부품은 그것을 씁니다 — search_materials →\n"
        "   get_material 로 카드 id 를 찾아 card_id 로 넘깁니다.\n"
        "3. list_unit_systems 로 단위계를 고릅니다. 받는 쪽 해석 모델이 mm·tonne\n"
        "   계인지 반드시 사람에게 물어봅니다 — 계가 섞이면 조용히 1000배\n"
        "   틀립니다.\n"
        "4. build_deck 으로 만들고, 건너뛴 부품과 합성 곡선 수를 그대로\n"
        "   보고합니다. 합성이 있으면 「실측이 아니다」 를 반드시 말합니다."
    )


def main() -> None:
    """기동. **기본은 127.0.0.1 이고, 밖에 열 때는 허용 Host 를 반드시 받는다.**

    ReportArchive 는 비-localhost 바인딩인데 허용 목록이 비면 **DNS rebinding
    보호를 껐다**(사내망 전제). 우리는 반대로 한다 — 목록 없이 밖에 열려고 하면
    거절하고 이유를 말한다. 조용히 보호를 끄는 기본값은 두지 않는다.
    """
    if os.environ.get("MATNEXUS_MCP_TRANSPORT", "streamable-http") == "stdio":
        mcp.run(transport="stdio")
        return

    host = os.environ.get("MATNEXUS_MCP_HOST", "127.0.0.1")
    allowed = [
        one.strip()
        for one in os.environ.get("MATNEXUS_MCP_ALLOWED_HOSTS", "").split(",")
        if one.strip()
    ]
    if host not in ("127.0.0.1", "localhost") and not allowed:
        raise SystemExit(
            f"MATNEXUS_MCP_HOST={host} 로 밖에 열려면 MATNEXUS_MCP_ALLOWED_HOSTS 를"
            " 함께 주세요(쉼표로 구분). 허용 Host 없이 열면 DNS rebinding 보호가"
            " 무의미해집니다."
        )
    mcp.run(
        transport="streamable-http",
        host=host,
        port=int(os.environ.get("MATNEXUS_MCP_PORT", "8012")),
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed or ["127.0.0.1:*", "localhost:*"],
        ),
    )


if __name__ == "__main__":
    main()
