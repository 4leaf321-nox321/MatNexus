"""물성 카드 — **해석에 들어가는 최종 산출물.**

앞 단계까지가 "이 재료가 이렇게 거동한다" 를 데이터로 보인 것이라면, 이것은 그
거동을 솔버가 읽는 모양으로 굳힌 것이다. 여기서 나온 값이 해석에 들어가고,
그 해석으로 설계가 정해진다.

## 상태 플래그만 둔다 (D8)

`draft → published → deprecated`. **리뷰 큐와 승인자는 두지 않는다** — 운영
규칙이 보이기 전에 절차를 만들면 그 절차가 일을 정의해 버린다. `published` 로
올리는 권한만 자료 관리자에게 준다(D12 — ADR 0035 가 부서 관리자에서 옮겼다).
확정을 **부탁하는 길**은 있다(2026-10-15) — 상태가 아니라 자료 관리자에게 가는 알림과
카드에 붙는 코멘트 한 줄이다(`routes.request_publish`).

## 물성의 갈래는 데이터다

전에는 `elastic`·`hardening`·`table` 이라는 **컬럼 셋**이었다. 점탄성을 더하려면
네 번째 컬럼이, 초탄성이면 다섯 번째가 필요했고 그때마다 마이그레이션·스키마·
화면이 딸려 왔다 — 폴리머 점탄성에서 D7 이 못 미친 45% 의 정체가 그것이다.

셋 다 **이미 JSONB 였다.** 안은 형식이 없는데 바깥의 컬럼 이름만 굳어 있었다.
지금은 `blocks` 한 칸이고, 무엇이 들어갈 수 있는지는 `matcore.cards` 레지스트리가
안다. 새 물성 1종에 드는 것은 `BlockSpec` 하나이고 마이그레이션은 0 이다.

## 불변이 아니다 — 대신 상태가 바뀐다

처리 결과·앙상블과 다른 점이다. 카드는 **사람이 검토하고 승인하는 대상**이라
초안 상태에서 고쳐질 수 있어야 한다. 다만 `published` 로 올라간 뒤에는 값을
바꿀 수 없다 — 그 값으로 해석이 돌았을 수 있기 때문이다. 고치려면 `deprecated`
로 내리고 새 카드를 만든다.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

#: 카드의 생애. **리뷰 큐는 없다**(D8) — 상태만 둔다.
PROPERTY_STATUSES = ("draft", "published", "deprecated")

#: 카드 코멘트(`PropertyCardRemark.kind`)의 종류 — 근거 이동 · 확정 요청 · 사람의 말. 통계 ·
#: 워크벤치도 센다(모듈끼리 못 부르니 이름을 여기 한 곳에 둔다, 2026-10-16).
REMARK_RELOCATED = "relocated"
REMARK_PUBLISH_REQUESTED = "publish_requested"
REMARK_COMMENT = "comment"

#: 카드 번호의 채번기(2026-10-16) — 재료 · 시료 · 시편 · 시험 번호와 같은 까닭으로 maxvalue 를
#: 둔다(`lpad` 는 넘치면 조용히 자른다, `materials.models.MATERIAL_CODE_SEQ`).
PROPERTY_CARD_CODE_SEQ = Sequence(
    "property_card_code_seq", metadata=Base.metadata, maxvalue=999_999
)


class PropertyCard(Base):
    """재료 하나의 물성 한 벌."""

    __tablename__ = "property_cards"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    material_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("materials.id"), index=True
    )
    test_type_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("test_types.id"), index=True, nullable=True
    )
    """어느 시험에서 나왔나. **빌 수 있다** — 시험이 하나도 없는 재료의 카드다.

    선언 물성만으로 만든 카드가 그렇다(ADR 0016). 여기에 아무 시험종류나 채워
    넣으면 그 카드가 인장시험에서 나온 것처럼 보이고, **덱을 받은 사람은 그
    숫자를 잰 값으로 읽는다.** 비어 있는 것이 사실이므로 비워 둔다."""

    orientation: Mapped[str | None] = mapped_column(String(10), index=True, nullable=True)
    """압연 방향 등. `test_type_id` 와 함께 빈다 — 시험을 안 했으면 방향도 없다.

    `"—"` 같은 자리표시를 넣지 않는 이유는 같다: 목록이 그것을 방향 이름으로
    줄 세우고, 나중에 그 값을 거르는 코드가 생긴다."""

    code: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'C-' || lpad(nextval('property_card_code_seq')::text, 6, '0')"),
    )
    """**불변 고유 번호** — `C-000038`(2026-10-16, ADR 0043 을 카드로 넓힘). 카드 이름은 사람이
    짓고 고칠 수 있고, 같은 재료에 「인장 MD」 가 여러 장이라 이름으로는 한 장을 가리키지
    못한다 — 덱 머리 · 메신저 · 확정 요청이 가리킬 손잡이는 이것이다. 지워도 재사용하지
    않는다."""
    label: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default="draft", index=True
    )
    """`draft` | `published` | `deprecated`. `published` 전환은 자료 관리자만(ADR 0035)."""

    ensemble_result_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("ensemble_results.id"), index=True, nullable=True
    )
    """어느 통계에서 나왔나. **근거의 뿌리다** — 통계가 지워져도 아래 스냅샷이 남는다."""

    source: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    """쓴 시험·표본 수·적합 구간. 카드가 자기 근거를 들고 있어야 한다."""

    blocks: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    """물성 블록 묶음 — `{블록 key: {values, rows, notes}}`.

    무엇이 들어갈 수 있는지는 **`matcore.cards` 레지스트리가 안다.** 여기서는
    이름을 하나도 모른다 — 그것이 새 물성을 더하는 값을 마이그레이션 0 으로
    만드는 자리다.

    지금 등록된 것: `elastic` · `hardening` · `table` · `viscoelastic`.

    **적합도를 값과 함께 담는다.** 파라미터만 남기면 그 값이 데이터와 얼마나
    맞는지 다시 알 수 없고, 그러면 카드를 믿을 근거가 사라진다."""

    point_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """소성 표의 점 수. **목록이 표를 안 읽고도 보여 줄 수 있어야 한다** —
    카드 하나의 표가 수천 점이다."""
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=True
    )
    edit_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    """편집을 받은 부서(ADR 0035) — 등록자 말고 이 부서 사람도 고친다. 뜻은
    `Material.edit_workspace_id` 와 같다. 카드에는 소속 칸이 없다 — 재료의 소속을 따른다."""
    published_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    """**누가 언제 올렸는지.** 이 값으로 해석이 돌았을 수 있어 흔적이 필요하다."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PropertyCardRemark(Base):
    """카드에 붙는 **코멘트** — 카드의 값·근거는 불변이라 따로 둔다(2026-09-29).

    근거 시험이 다른 재료로 옮겨졌을 때(두께를 잘못 넣은 시편을 바로잡을 때) 그 사실을 카드에
    남긴다. 확정 카드라도 옮기는 것은 막지 않는다 — 막으면 잘못 넣은 자료를 영영 못 고친다.
    대신 카드를 보는 사람이 「이 값의 근거 일부가 다른 두께의 재료로 갔다」 를 알게 한다.

    카드 행에 적지 않는 이유: 확정 카드는 값도 근거도 안 바뀌어야 하는데, 한 행에 섞어 두면
    「카드가 바뀌었다」 와 「카드에 말이 붙었다」 를 구별할 수 없다(AGENTS.md — 불변과 가변을
    섞지 않는다).
    """

    __tablename__ = "property_card_remarks"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    card_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("property_cards.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(40), default="comment")
    """`relocated`(근거 시험이 다른 재료로 옮겨짐) · `publish_requested`(확정 요청,
    2026-10-15) · `comment`."""
    message: Mapped[str] = mapped_column(Text)
    """서버가 적는 사실 — 「근거 시험 2건이 SECC_MDOI_1.2 로 옮겨졌습니다」."""
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    """사람이 적은 말. 비어도 된다."""
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    """무엇이 어디로 갔는지(시험 id · 옮겨 간 재료) — 되짚을 때 쓴다."""
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        # 쓴 사람 — 계정을 지우면 「알 수 없음」(SET NULL). 승계하지
        # 않는다(`dependents.AUTHORED`).
        PgUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UnitSystemDef(Base):
    """사용자가 만든 덱 단위계 — **질량·길이·시간 셋만 저장한다.**

    나머지 기호·인수는 읽을 때마다 `matcore.export.systems.derive` 가 만든다(2026-09-05).
    인수를 저장하면 `matcore.units` 표가 고쳐졌을 때 저장된 것이 낡는다 — 저장소가 여섯
    군데에서 걷어낸 그 함정이다. 붙박이 계(SI · mm·N·tonne)는 여기 없다.
    """

    __tablename__ = "unit_systems"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    key: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    """파일 이름과 API 인자에 들어가는 이름. `mm_kg_ms`."""
    label: Mapped[str] = mapped_column(String(100))
    mass: Mapped[str] = mapped_column(String(20))
    length: Mapped[str] = mapped_column(String(20))
    time: Mapped[str] = mapped_column(String(20))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ExportFormatHold(Base):
    """기본 제공 형식(코드 렌더러)의 **사용 중단** — 고쳐 배포할 때까지 메뉴에서 내린다.

    코드로 만든 형식은 화면에서 고칠 수 없다(ADR 0023·0037). 틀린 것이 발견되면 고쳐
    배포하기까지 공백이 생기고, 그 사이 사람들은 틀린 덱을 계속 내려받는다. 이 행이 있으면
    그 형식이 목록·카드의 「낼 수 있는 형식」·내려받기에서 빠진다. **다시 쓰면 행을 지운다** —
    걸었던 일과 푼 일은 감사 기록에 남는다(누가·언제·왜).
    """

    __tablename__ = "export_format_holds"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    """코드 렌더러의 key(`dyna_viscoelastic` 등)."""
    reason: Mapped[str] = mapped_column(Text)
    """왜 내렸나 — 목록과 내려받기 거절 메시지에 그대로 나온다."""
    held_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    held_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ExportProfile(Base):
    """솔버 덱을 **어떻게 적을지** 를 담은 규칙. 코드가 아니라 데이터다(ADR 0023).

    `FormatProfile` 이 장비 파일을 **읽는** 쪽에서 이미 푼 문제의 반대 방향이다.
    거기서 배운 것이 그대로 여기 온다: 새 솔버마다 요청 → 개발 → 배포가 도는
    동안 해석은 못 나간다. 쓰는 솔버가 Abaqus·OptiStruct·Radioss·ANSYS
    Mechanical·LS-DYNA… 로 늘면 그 사슬이 매번 돈다.

    `definition` 의 모양은 `matcore/export/template` 이 정의한다. JSONB 인 이유도
    같다 — 줄 문법이 솔버를 겪으면서 는다. 컬럼으로 쪼개면 새 문법마다
    마이그레이션이고, 그러면 배포 없이 대응한다는 목적이 무너진다.

    **코드 렌더러를 덮지 못한다.** 같은 `key` 는 저장할 때 막는다 — 덮게 두면
    코드 쪽 검증(키워드 확인·물리적 타당성)을 정의 하나가 조용히 우회한다.
    """

    __tablename__ = "export_profiles"
    __table_args__ = (
        Index(
            # **전사에서 하나다**(ADR 0035). key 가 곧 덱 형식 이름이라, 둘이면 덱을
            # 낼 때 어느 정의로 적을지가 사람마다 달라진다.
            "uq_export_profiles_key",
            "key",
            unique=True,
            # **지운 행은 key 를 잡아 두지 않는다** — 재료가 그대로 터졌다(2026-08-28).
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    key: Mapped[str] = mapped_column(String(50), index=True)
    """덱 형식 이름. 비워 두면 서버가 짓는다(`deck_1a2b3c4d`)."""
    label: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    owner_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("workspaces.id"), index=True, nullable=True
    )
    """**등록한 부서** — 권한이 아니다(ADR 0035). `NULL` 이면 부서 없이 올린 것이다.

    부서마다 쓰는 솔버가 다르다. 그리고 같은 솔버라도 **사업부마다 덱 관례가
    다르다** — 어느 키워드를 쓰는지, 표를 몇 줄로 자르는지. 그 지식은 해석을
    돌리는 사람에게 있지 시스템 관리자에게 없다.

    전에는 같은 key 의 부서 것이 전역을 덮었는데, key 가 전사에서 하나가 되면서
    (ADR 0035) 덮을 것이 없다 — 사업부의 덱 관례는 **다른 형식**으로 목록에 나란히
    뜨고, 사람이 이름을 보고 고른다."""

    definition: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    """줄 차례·값 자리·칸 폭·`needs`. `matcore/export/template` 참조."""

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=True
    )
    """등록자 — 이 정의를 고치는 첫째 사람(ADR 0035)."""
    edit_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    """편집을 받은 부서(ADR 0035) — 등록자 말고 이 부서 사람도 고친다. 뜻은
    `Material.edit_workspace_id` 와 같다. 등록 부서(`owner_workspace_id`)는 권한이 아니다."""
    seed_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    """**씨앗이 마지막으로 쓴 내용의 지문**(이름 · 설명 · 정의, ADR 0047). 사람이 만든
    정의는 `NULL` 이다.

    기본 형식의 정의판은 배포가 넣고 고친다(`scripts/import_export_profiles.py`). 지금
    내용이 이 지문과 같아야 「아무도 손대지 않았다」 — 그때만 새 씨앗으로 바꾼다. 화면이나
    AI 가 고치면 지문과 어긋나서 배포가 더는 덮지 않는다. 표에는 「누가 마지막에
    고쳤나」 가 없고 `updated_at` 은 켜고 끄기에도 움직여서, 이것 말고는 가를 길이 없었다."""
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    """지운 때. **행은 남는다** — 휴지통에서 되살린다(ADR 0023 5단계)."""


class CardBlock(Base):
    """화면에서 만든 **카드 항목란**. 코드가 아니라 행이다(ADR 0033).

    행 하나가 `matcore.cards.BlockSpec` 하나이고, 기동할 때와 저장할 때 레지스트리에
    얹는다 — 계산식(`Formula`, ADR 0030)이 쓰는 방식 그대로다.

    ## 왜 생겼나

    새 물성 갈래를 카드에 싣고 덱까지 보내려면 조각이 셋인데(항목란 · 채우는 계산 ·
    덱에 쓰는 규칙), **가운데만 빼고 둘은 이미 화면에서 된다.** 계산식 편집기는 「어느
    블록에 넣을지」 를 드롭다운으로 고르게까지 하고 있었다. 그래서 r값 하나 싣자는
    요구에도 배포가 돌았다.

    ## 내장은 못 덮는다

    내장 12개는 코드에 그대로 두고 **표는 추가만** 한다. 덮게 두면 그 물성을 내는
    계산이 조용히 다른 칸을 보게 되고, 덱을 열어 보기 전까지 안 드러난다. 같은
    판단이 `ExportProfile` 에도 있다(코드 렌더러를 못 덮는다).
    """

    __tablename__ = "card_blocks"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    key: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    """카드 `blocks` 의 키이자 덱 정의가 가리키는 이름. **점을 못 쓴다** — 덱 정의가
    값을 `블록.슬롯` 으로 가리키고 그 해석이 첫 점 기준이다. 한 번 나가면 안 바꾼다."""
    label: Mapped[str] = mapped_column(String(120))
    help: Mapped[str] = mapped_column(Text, default="", server_default="")
    """이 항목란이 무엇인지 한 줄. **화면에 그대로 뜬다.**"""

    produces: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    """담는 값들의 선언.

    `[{"key": "r_bar", "label": "평균 이방성", "si_unit": "1", "property_key": ...}]`."""
    rows: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    """표의 열 선언. 비어 있으면 이 항목란에는 표가 없다."""

    sort_order: Mapped[int] = mapped_column(Integer, default=200, server_default="200")
    """화면 순서. 기본 200 — **내장 블록들 뒤다.**"""
    kind_priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    """이 항목란이 들어 있으면 카드의 **종류**가 되는가. 비우면 종류가 아니다."""
    curve_x: Mapped[str | None] = mapped_column(String(60), nullable=True)
    curve_y: Mapped[str | None] = mapped_column(String(60), nullable=True)
    """표가 **점 곡선**이면 (x 열, y 열). 덱 정의가 중복을 묶고 단조성을 보는 근거다."""
    from_tests: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    """이 항목란을 내는 시험 종류 키. 준비도가 「없다 → 이 시험을 하면 생긴다」 를
    답하는 근거다."""
    measured: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    """값이 **시험에서 나오는가.** 등급 판정이 표본 수로 등급을 매길지 정하는 데 쓴다 —
    코드의 목록(`card_tiers`)에 이름을 더하러 가지 않게 여기서 선언한다."""
    cross_orientation: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    """이 항목란의 값이 **여러 방향을 함께 써서** 나오는가(ADR 0034).

    카드 한 장은 방향 하나다. 그 예외를 켜는 것은 카드를 만드는 쪽의 판단이 아니라
    항목란의 선언인데, 그 선언을 **코드로 만든 블록만** 할 수 있었다. 그래서 화면에서
    「세 방향을 합친 값」 항목란을 만들면 만들기는 되고 **그걸 든 카드를 저장할 때
    422 로 막혔다**(「방향이 3가지 섞여 있습니다」) — 왜 막히는지는 화면 어디에도
    없었다. 라미네이트·적층처럼 방향을 가로지르는 물성이 화면으로 올 자리다."""

    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    """계산이 달라지는 칸을 고치면 오른다. 이름·설명은 안 올린다."""
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    """끄면 레지스트리에서 빠진다. **옛 카드의 값은 그대로 남는다.**"""

    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
