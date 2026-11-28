"""재료 계층 — 재료 → 시료 → 시편.

**참조는 UUID, 이름은 사람용.** 기존 앱(MaterialAppVer2)은 조합한 문자열이 곧
키였다. 그래서 Grade 오타 하나를 고치면 그 재료를 가리키던 하위 데이터가 전부
끊어졌고, 값이 하나 비면 이름 칸이 사라져 다른 재료와 같은 이름이 될 수 있었다.
여기서는 `record_name` 이 표시와 중복 방지만 맡으므로, 언제든 고쳐도 안전하다.

계층을 나눈 기준:

- **재료**는 규격이다. Grade·Details·스펙두께까지. 0.45t 와 1.0t 는 실무에서
  별도 자재로 구매·관리되고 압연 이력이 달라, 섞으면 편차 통계가 오염된다.
- **시료**는 실물 한 덩이다. 로트·벤더·생산일이 여기 붙는다. 시료 편차 분석의
  단위이기도 하다.
- **시편**은 시료에서 잘라낸 조각이다. **방향(MD/TD/DD)이 여기 있다** — 방향은
  자를 때 정해지는 시편의 속성이지 재료의 속성이 아니다. 재료에 두면 한 재료의
  r값이나 Hill48 파라미터를 구할 때 서로 다른 재료 셋을 묶어야 한다.

수치는 전부 **SI 기본단위**로 저장한다(m·kg·s·Pa·K). 사람이 입력할 때 쓴 단위는
`input_units` 에 남겨 역추적할 수 있게 한다 — 컬럼마다 단위 컬럼을 두면 스키마가
두 배가 되므로 한 칸에 모은다.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

#: 시편 방향. 등방성 재료(수지 등)는 `NA`.
ORIENTATIONS = ("MD", "TD", "DD", "NA")

#: 재료 고유 번호의 채번기. metadata 에 붙어 `create_all`(테스트)도 만든다 —
#: 운영은 마이그레이션이 만들고 백필 뒤 setval 한다.
#:
#: **maxvalue 를 두는 이유**: 번호는 `lpad(n, 6, '0')` 로 적는데 lpad 는 6자리를
#: 넘으면 **조용히 자른다** — `M-1000000` 이 `M-100000` 이 되어 중복 유니크
#: 충돌로도 안 잡힐 수 있다. 넘치면 nextval 이 시끄럽게 실패하는 쪽을 고른다.
#: 그날이 오면 자릿수를 늘리는 마이그레이션 한 장이면 된다.
MATERIAL_CODE_SEQ = Sequence("material_code_seq", metadata=Base.metadata, maxvalue=999_999)

#: 시료 · 시편 번호의 채번기(ADR 0043) — 재료와 같은 까닭으로 maxvalue 를 둔다.
SAMPLE_CODE_SEQ = Sequence("sample_code_seq", metadata=Base.metadata, maxvalue=999_999)
SPECIMEN_CODE_SEQ = Sequence("specimen_code_seq", metadata=Base.metadata, maxvalue=999_999)


class Material(Base):
    """재료 규격.

    `owner_workspace_id` 가 NULL 이면 **전역 재료**다. 승격은 이 컬럼을 NULL 로
    바꾸는 UPDATE 한 줄이고, 하위(시료·시편·시험)는 항상 워크스페이스 소속이라
    손댈 것이 없다. 전역 재료 밑에 여러 부서의 시료가 공존해야 하기 때문이다.

    이 컬럼을 처음부터 nullable 로 두는 이유가 전부 여기 있다. 나중에 NOT NULL
    에서 바꾸려면 마이그레이션에 더해 모든 조회 코드를 고쳐야 한다.
    """

    __tablename__ = "materials"
    __table_args__ = (
        # **지운 행은 이름을 잡아 두지 않는다**(부분 인덱스, 2026-08-28).
        #
        # 전에는 그냥 유니크 제약이라 **지워진 행까지 셌다.** 소프트 삭제라
        # 행은 남는데 목록에서는 사라지므로, 지운 이름으로 다시 만들려 하면
        # 「이미 있습니다」 가 나오면서 **화면 어디에도 그 재료가 없었다.**
        # 복구 기능도 없어 빠져나갈 길이 아예 없었다.
        #
        # 이관에서 그대로 터졌다 — 이관은 한 번에 안 끝나고 이름 규칙을 고쳐
        # 다시 돌리는 일인데, 잘못 들어간 것을 지우고 다시 돌리면 그 재료 아래가
        # 통째로 안 들어간다(금속 계열 전부가 그렇게 막혔다).
        #
        # **채번은 그대로 둔다.** `next_sample_seq` 는 지운 번호를 여전히 재사용
        # 하지 않는다 — 자동으로 붙이는 이름이 옛 문서의 것과 겹치면 안 된다.
        # 여기서 푸는 것은 **사람이나 파일이 이름을 지정했을 때**뿐이다.
        Index(
            "uq_materials_scope_record_name",
            "owner_workspace_id",
            "record_name",
            unique=True,
            # PG15+. 없으면 NULL != NULL 이라 **전역 재료끼리 같은 이름이 허용된다**
            # — 유니크를 두는 이유가 바로 사라진다. 서버는 17.5.
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # **검색용 trigram 인덱스.** `ILIKE '%낱말%'` 은 B-tree 를 못 탄다 —
        # 앞의 와일드카드 때문에 어느 접두사부터 볼지 정할 수가 없다.
        #
        # 여기 있는 컬럼과 `routes._SEARCH_COLUMNS` 는 **정확히 같아야 한다.**
        # `OR` 가지 하나가 색인이 없으면 그것 때문에 전 행을 훑게 되어 나머지
        # 인덱스가 통째로 무의미해진다(실측: 6개 OR 118ms vs 4개 OR 4.6ms).
        Index(
            "ix_materials_record_name_trgm",
            "record_name",
            postgresql_using="gin",
            postgresql_ops={"record_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_materials_alias_trgm",
            "alias",
            postgresql_using="gin",
            postgresql_ops={"alias": "gin_trgm_ops"},
        ),
        Index(
            "ix_materials_family_trgm",
            "family",
            postgresql_using="gin",
            postgresql_ops={"family": "gin_trgm_ops"},
        ),
        Index(
            "ix_materials_category_trgm",
            "category",
            postgresql_using="gin",
            postgresql_ops={"category": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    owner_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("workspaces.id"), index=True, nullable=True
    )
    """NULL = 전역. 삭제는 막는다(NO ACTION) — 부서를 지운다고 시험 데이터가
    사라지면 안 된다. 어떤 것이 걸려 있는지는 `shared/dependents.py` 가 알려준다."""

    code: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'M-' || lpad(nextval('material_code_seq')::text, 6, '0')"),
    )
    """**불변 고유 번호** — `M-000123`. DB 가 채번하고, 만든 뒤 절대 안 바뀐다.

    `record_name` 은 기준정보(Grade 등) 개명이 이름을 연쇄로 바꾸는 설계라(ADR
    0004) 문서·라벨·구두로 재료를 지칭할 **안 바뀌는 손잡이**가 따로 필요했다
    (사용자 결정 2026-09-05, MaterialTwin 이식에서 — 저쪽 카탈로그 재료의
    `material_code` 와는 별개다). 삭제된 재료의 번호도 재사용하지 않는다 —
    옛 문서가 그 번호로 이 재료를 가리키고 있다."""

    record_name: Mapped[str] = mapped_column(String(200), index=True)
    """`SECC_MDOI_1.0`. `matcore.naming.material_name` 이 만든다. 사람용이다."""
    alias: Mapped[str | None] = mapped_column(String(200), nullable=True)
    """'도어 이너 강판' 처럼 부르기 쉬운 이름. 유니크가 아니고 언제든 바뀐다.

    record_name 에 자유 문자열을 덧붙이지 않고 따로 두는 이유: 덧붙일 수 있으면
    `SECC_MDOI_1.0` 과 `SECC_MDOI_1.0_재시험용` 이 둘 다 통과해 같은 재료가 두 개
    생긴다. 유니크 제약이 무력화된다."""

    family: Mapped[str] = mapped_column(String(50))
    category: Mapped[str] = mapped_column(String(50))
    grade: Mapped[str] = mapped_column(String(100))
    details: Mapped[str | None] = mapped_column(String(100), nullable=True)
    """같은 규격인데 구분해야 할 때 쓴다(개발 A안/B안 등). 이름의 한 칸을
    차지하므로, 비어 있으면 `-` 가 들어가고 칸 수는 유지된다."""
    family_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    category_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    grade_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    """Grade 기준정보(ADR 0010). **이 값이 재료 이름을 만든다**(ADR 0004) —
    기준정보 값 이름을 고치면 재료 이름과 그 아래 시료·시편·시험 이름이 전부
    따라 바뀐다."""

    spec_thickness_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    """SI(m). 입력은 mm 로 받는다. **규격 두께이고 이름의 한 칸이다** — 계산에
    쓰는 것은 시편의 실측 두께(`Specimen.thickness_m`)다. 1.0t 판재를 재면
    0.98 이 나오는데, 둘을 합치면 규격이 흔들리거나 계산이 틀린다."""

    # 용도(적용 제품·부위)는 적용 부품(`material_parts`) 줄에 있다. 한 재료가 여러 부품에
    # 들어가는 것이 보통이라 칸 하나로는 못 담는다 — v1.89.0 에 칸에서 옮겼고, ADR 0064 에서
    # 부품코드 · 사업부 · 출처를 함께 담는 줄이 됐다.

    density_si: Mapped[float | None] = mapped_column(Float, nullable=True)
    """공칭 밀도 SI(kg/m³). 문헌값·등급값이다.

    **로트마다 재는 값은 시료에 있다**(`Sample.density_si`). 강판은 로트가
    달라도 7850 이지만 복합재·발포재·소결재는 실제로 다르다 — 그래서 두 층을
    둔다. 카드는 시료 실측을 먼저 보고 없으면 이 값을 쓴다."""

    poisson_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    """**재료의 성질이다. 시료가 아니다.**

    같은 Grade 의 다른 로트가 푸아송비가 다르지 않다. 게다가 인장시험은 이 값을
    주지 않는다 — 횡변형을 따로 재야 한다. 들어오는 값은 대개 문헌값이고,
    그것은 재료 등급에 붙는다.

    전에는 시료에 있었다. 로트 5개에 0.3 을 다섯 번 적어야 했고, 그중 하나를
    0.28 로 고치면 같은 재료가 두 값을 갖게 됐다."""

    column_evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    """기본 칸(`density` · `poisson_ratio`)의 **근거** — 선언 물성 줄과 같은 모양(2026-11-14,
    VOC 50). 문헌에서 받아 온 값이면 출처 · 근거 문서 · 문헌 등급을 든다. 없으면 출처를 모르는
    값이다(카드 등급 3). `materials/column_evidence.py` 가 쓴다."""

    declared_properties: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    """**시험이 주지 않는 물성.** 사람이 문헌·규격·밀시트를 보고 적는다.

    탄성계수는 처리 결과에서만 왔고 선팽창계수(CTE)·비열·열전도율은 자리가 아예
    없었다 — 그런데 그것들은 인장시험이 안 준다. 시험을 안 한 재료가 대부분인데
    그 재료로는 해석용 카드를 만들 수 없었다.

    한 줄의 모양:

        item        물성 항목(기준정보 `property_item`)의 값. `"탄성계수"`
        value_si    **언제나 정본 SI.** 사람이 GPa 로 적어도 저장은 Pa 다
        input_unit  사람이 적은 단위. 화면이 그대로 되돌려 보여 준다
        source      `literature` · `standard` · `datasheet`(제품 시트) ·
                    `millsheet`(로트 성적서) · `estimate`
        reference   **어느 문서인가.** "KS D 3512 표 3", "MTC-2024-0812"
        temperature_k  잰 온도. 비면 상온으로 본다

    **출처가 필수다.** 이 저장소는 카드가 자기 근거를 들고 있어야 한다는 원칙
    위에 서 있다(ADR 0009·0012). 값만 있고 어디서 왔는지 모르면, 그 값으로 돌린
    해석의 근거를 나중에 되짚을 수 없다.

    **왜 컬럼이 아니라 JSONB 인가:** 항목 목록을 부서가 정한다(D7). 컬럼으로
    두면 물성 하나를 더할 때마다 마이그레이션이고, 재료 표가 물성 창고가 된다.

    **왜 재료인가:** Grade 가 같으면 같은 값이다 — 푸아송비를 시료에서 재료로
    옮긴 것과 같은 판단이다. 롯마다 다른 밀시트 값(항복강도 등)은 시료 층의
    일이고 아직 안 만들었다."""

    input_units: Mapped[dict[str, str]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    legacy_id: Mapped[str | None] = mapped_column(String(200), index=True, nullable=True)
    """기존 앱의 `Technical Data ID`. '이 데이터가 예전 앱의 어느 레코드였나'를
    나중에 답할 수 있게 보관만 한다."""

    registered_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=True
    )
    """소유 컬럼 이름 규약(개발계획 Phase 1-3). 이 이름을 쓰면 계정 삭제 시
    자료 승계가 자동으로 편입된다. **고칠 권한의 첫째 자리다**(ADR 0035)."""
    edit_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    """**편집을 받은 부서**(ADR 0035). 등록자 말고 이 부서 사람도 고친다. 비어 있으면
    등록자와 자료 관리자만 고친다.

    소속(`owner_workspace_id`)과 다른 칸이다 — 소속은 누구 팀 자료인지와 이름이
    겹치는 범위를 정하고, 이 칸은 권한만 정한다. 둘을 한 칸에 두면 「새 자료는
    등록자만」 을 표현할 수 없다(소속은 비울 수 없다). 부서를 지우면 부여만 끊긴다."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )


#: 용도 축 — 기준정보 슬러그와 **같은 이름**이다(`product`·`part`).
#: 문자열을 새로 짓지 않는다: 두 이름이 생기면 매핑 표가 하나 더 필요해진다.
USE_AXES = ("product", "part")


#: 적용 부품의 출처 — 직접 입력 · BOM 가져오기 · 예전 「적용 제품 · 파트」 칸에서 옮겨 온 것.
PART_SOURCES = ("manual", "bom", "legacy")


class MaterialPart(Base):
    """재료가 쓰이는 **부품 한 줄** — 파트명 · 제품 · 부품코드 · 사업부 · 출처(ADR 0064).

    ## 왜 칩이 아니라 줄인가

    처음에는 「적용 제품」 · 「적용 파트」 를 따로 칩으로 받았다(`material_uses`, v1.89.0 —
    한 칸에 `도어이너/후드이너` 를 밀어 넣던 것을 막으려고). 그런데 한 재료가 **부품 50개**에
    들어가자(2026-10-21 사용자 보고) 칩 스무 개 상한에 걸렸고, 무엇보다 「어느 제품의 어느
    파트인지」 · 부품코드 · 사업부를 담을 자리가 없었다. BOM 에서 오는 것은 이 넷이 한 줄이다.

    ## 이름 셋은 기준정보다

    파트명 · 제품 · 사업부는 기준정보 값(축 `part` · `product` · `division`)을 가리킨다(ADR
    0010) — 이름을 고치거나 합치면 여기도 따라오고, 「쓰는 곳」 을
    센다(`vocabulary._COUNT_SOURCES`).
    **부품코드는 글자 그대로다** — 사업부 · BOM 마다 체계가 달라 기준정보로 묶을 것이 아니다.

    ## 같은 줄은 서비스가 가린다

    같은 BOM 을 두 번 붙여넣는 것이 가장 흔하다 — 파트 · 제품 · 부품코드 · 사업부의 비교키가
    같으면
    같은 줄이다(`parts._row_key`). 열쇠를 칸으로 저장하지 않는다: 기준정보 이름을 고치거나
    합치면
    이 표의 이름이 SQL 로 바뀌는데(`vocabulary.rename` · `merge`) 저장해 둔 열쇠는 그대로
    남는다.

    ## 이름에는 안 들어간다

    Grade 와 달리 고쳐도 재료 이름이 안 바뀐다(ADR 0004). 재료 응답의 `applied_products` ·
    `applied_parts` 는 이 줄들에서 뽑은 이름 목록이다(`parts.summary`) — 목록 · 검색 · MCP 가
    그대로 읽는다.
    """

    __tablename__ = "material_parts"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    material_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("materials.id"), index=True
    )
    part_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True
    )
    part_name: Mapped[str | None] = mapped_column(String(200))
    product_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True
    )
    product_name: Mapped[str | None] = mapped_column(String(200))
    part_code: Mapped[str | None] = mapped_column(String(100), index=True)
    """부품코드(품번) — 글자 그대로. 사업부마다 체계가 달라 기준정보가 아니다."""
    division_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True
    )
    division_name: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    """`manual` · `bom` · `legacy`(예전 칩에서 옮김)."""
    source_ref: Mapped[str | None] = mapped_column(String(200))
    """어느 BOM 에서 왔나 — 사람이 적은 이름(파일명 · 모델명)."""
    note: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    """사람이 적은 순서. 이름 목록(`applied_*`)이 이 차례로 선다."""
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Sample(Base):
    """실물 한 덩이. 시료 편차 분석의 단위.

    이름은 **일련번호**로 짓고 로트번호는 속성으로 둔다. 시료를 먼저 등록하고
    로트를 나중에 확인하는 일이 흔한데, 로트가 이름에 들어가 있으면 그때 이름이
    바뀐다. 로트를 관리하지 않는 재료도 있어서, 이름을 로트에 맡기면 그쪽은
    이름을 지을 수 없다.
    """

    __tablename__ = "samples"
    __table_args__ = (
        # 재료 안에서 채번한다. 워크스페이스별로 채번하면 전역 재료 밑에서
        # 서로 다른 부서의 시료가 같은 이름을 갖는다.
        # **지운 행은 번호를 잡아 두지 않는다** — 재료와 같은 이유다(Material 참고).
        Index(
            "uq_samples_material_seq_no",
            "material_id",
            "seq_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # **부분 일치 검색용 trigram.** `ILIKE '%낱말%'` 은 B-tree 를 못 탄다 —
        # 앞의 와일드카드 때문에 어느 접두사부터 볼지 정할 수가 없다. 재료가 이미
        # 같은 이유로 넷을 갖고 있고, 시편 표에 열별 거르기가 생기면서 여기도
        # 같은 자리가 됐다(v1.128.0).
        Index(
            "ix_samples_record_name_trgm",
            "record_name",
            postgresql_using="gin",
            postgresql_ops={"record_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_samples_lot_no_trgm",
            "lot_no",
            postgresql_using="gin",
            postgresql_ops={"lot_no": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("workspaces.id"), index=True
    )
    material_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("materials.id"), index=True
    )

    seq_no: Mapped[int] = mapped_column(Integer)
    code: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'S-' || lpad(nextval('sample_code_seq')::text, 6, '0')"),
    )
    """**불변 고유 번호** — `S-000041`(ADR 0043). 이름은 밑줄로 엮여 길고 재료 개명 · 다른
    두께로 옮기기에 따라 바뀐다 — 말 · 문서 · 라벨이 가리킬 손잡이는 이것이다. 지워도
    재사용하지 않는다."""
    record_name: Mapped[str] = mapped_column(String(300), index=True)
    alias: Mapped[str | None] = mapped_column(String(200), nullable=True)

    lot_no: Mapped[str | None] = mapped_column(String(100), index=True, nullable=True)
    """관리하는 팀도, 안 하는 팀도 있다. 있으면 표시·검색·통계 축으로 쓴다.
    한 로트에서 시료를 여러 개 뜨는 것이 정상이므로 유니크가 아니다."""

    manufacturer: Mapped[str | None] = mapped_column(String(100), nullable=True)
    manufacturer_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("vocabulary_terms.id"),
        index=True,
        nullable=True,
    )
    """제조사 기준정보(ADR 0010). **문자열과 나란히 둔다 — 아직 옮기는 중이다.**

    한 번에 바꾸면 롤백할 데가 없고, 백필 도중에 반쯤 옮겨진 상태로 서비스가
    돈다. 그래서 세 번에 나눈다:

        Expand   지금. FK 를 더하고 쓰기는 양쪽에. 읽기는 아직 문자열
        Backfill 문자열에서 값을 만들고 FK 를 채운다
        Contract 읽기를 FK 로 옮기고, 한 릴리스 검증한 뒤 문자열을 지운다
    """
    distributor: Mapped[str | None] = mapped_column(String(100), nullable=True)
    primary_vendor: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sales_type: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # 기준정보(ADR 0010). 유통사와 주 벤더는 **같은 축**을 가리킨다 — 같은 회사가
    # 로트에 따라 둘 중 어느 쪽도 될 수 있다.
    distributor_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    primary_vendor_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    sales_type_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    production_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    """용도(적용 제품·부위)는 여기 없다. 재료로 올렸다 — 로트마다 달라지는 값이
    아니고, 시료에 두면 재료 단위로 물어볼 수가 없다."""

    density_si: Mapped[float | None] = mapped_column(Float, nullable=True)
    """**이 로트에서 실제로 잰 밀도** SI(kg/m³). 공칭은 재료에 있다.

    기존 앱은 `tonne/mm³` 로 저장했다 — Abaqus 단위계다. 저장을 특정 솔버에
    맞추면 다른 솔버를 붙일 때 어디서 변환됐는지 추적이 안 된다.

    푸아송비는 여기 없다. 재료로 올렸다 — 로트마다 달라지는 값이 아니고,
    같은 값을 로트 수만큼 적게 하면 그중 하나만 고쳐지는 일이 생긴다."""

    declared_properties: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    """**밀시트가 준 값들**(ADR 0016). 재료의 같은 이름 칸과 층이 다르다.

        문헌·규격   Grade 가 같으면 같다   E · ν · α · Cp · k   → 재료
        밀시트      로트마다 다르다        항복강도 · 인장강도    → 여기

    밀시트는 **「이 로트가 규격에 맞나」를 증명하는 문서**지 물리 상수표가
    아니다(EN 10204 3.1). 그 값을 재료에 적으면 첫 로트의 값이 그 Grade 전체의
    값이 되고, 두 번째 로트가 들어오는 순간 둘 중 하나가 조용히 진다.

    **우리가 잰 값에 대응이 있다** — 처리 결과의 `proof_stress`·
    `tensile_strength` 가 같은 물성이다. 그래서 이 칸은 기록으로 끝나지 않고
    「밀시트가 말한 값과 우리가 잰 값이 맞나」를 물을 수 있게 한다."""

    input_units: Mapped[dict[str, str]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    legacy_id: Mapped[str | None] = mapped_column(String(200), index=True, nullable=True)

    registered_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=True
    )
    edit_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    """편집을 받은 부서(ADR 0035) — 등록자 말고 이 부서 사람도 고친다. 뜻은
    `Material.edit_workspace_id` 와 같다. 소속(`workspace_id`)은 권한이 아니다."""
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )


class Specimen(Base):
    """시료에서 잘라낸 조각. 방향이 여기서 정해진다.

    실측 치수(두께·폭·게이지길이)를 시편에 두는 이유: 시험 조건이 아니라 시편의
    물리적 성질이다. 같은 시편으로 두 번 시험하면 치수는 같다.
    """

    __tablename__ = "specimens"
    __table_args__ = (
        # **지운 행은 자리를 잡아 두지 않는다** — 재료와 같은 이유다(Material 참고).
        Index(
            "uq_specimens_sample_dir_seq_no",
            "sample_id",
            "orientation",
            "seq_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # **부분 일치 검색용 trigram.** `ILIKE '%낱말%'` 은 B-tree 를 못 탄다 —
        # 앞의 와일드카드 때문에 어느 접두사부터 볼지 정할 수가 없다. 재료가 이미
        # 같은 이유로 넷을 갖고 있고, 시편 표에 열별 거르기가 생기면서 여기도
        # 같은 자리가 됐다(v1.128.0).
        Index(
            "ix_specimens_record_name_trgm",
            "record_name",
            postgresql_using="gin",
            postgresql_ops={"record_name": "gin_trgm_ops"},
        ),
        # 규격이 특히 이 표의 열쇠다 — 「E8 박판형 시편 전부」 가 이 화면을 만든
        # 물음이었다.
        Index(
            "ix_specimens_standard_trgm",
            "standard",
            postgresql_using="gin",
            postgresql_ops={"standard": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("workspaces.id"), index=True
    )
    sample_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("samples.id"), index=True
    )

    seq_no: Mapped[int] = mapped_column(Integer)
    orientation: Mapped[str] = mapped_column(String(10), index=True)
    """MD/TD/DD/NA. 이름의 한 칸이므로 비울 수 없다 — 모르면 `NA`."""
    code: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'P-' || lpad(nextval('specimen_code_seq')::text, 6, '0')"),
    )
    """**불변 고유 번호** — `P-000187`(ADR 0043). 이름은 밑줄로 엮여 길고 재료 개명 · 다른
    두께로 옮기기에 따라 바뀐다 — 말 · 문서 · 라벨이 가리킬 손잡이는 이것이다. 지워도
    재사용하지 않는다."""
    record_name: Mapped[str] = mapped_column(String(300), index=True)

    standard: Mapped[str | None] = mapped_column(String(100), nullable=True)
    standard_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("vocabulary_terms.id"), index=True, nullable=True
    )
    """시편 규격(ASTM E8 subsize, JIS 5호 …). **시편을 어떻게 잘랐는가다.**

    전에는 시험 조건에 있었다. 그런데 규격은 시험할 때 정하는 것이 아니라 자를
    때 정해지고, **아래 게이지 길이·폭을 정하는 쪽**이다 — 정해지는 값은 시편에,
    정하는 값은 시험에 있어 인과가 반대로 놓여 있었다.

    장비 파일에도 없다. Zwick `.tra` 가 주는 시편 정보는 번호·두께 a0·폭 b0
    셋뿐이고(실측 112건 전수 확인), 규격은 사람이 아는 값이다 — 게이지 길이가
    원본에 없는 것과 같은 이유다.

    시험마다 넣게 하면 같은 시편의 시험 두 건에 다른 규격이 적히는 것을 막을
    방법이 없었다.
    """

    thickness_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    width_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    gauge_length_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    """**평판을 전제한 옛 컬럼 셋.** 환봉에는 직경이 필요한데 여기 자리가 없다.

    `dimensions` 로 옮기는 중이다(ADR 0010 Expand). 둘 다 채워 두고, 읽는 쪽은
    `dimensions` 를 먼저 본다 — 문자열 컬럼과 기준정보를 나란히 들고 있는 것과
    같은 단계다."""

    dimensions: Mapped[dict[str, float]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    """실측 치수. 키는 **그 시편의 규격이 정한 칸 이름**이고 값은 SI 다.

    고정 컬럼 셋으로는 모양마다 다른 치수를 담을 수 없다 — 환봉은 직경 하나이고
    관은 외경·내경이다. 규격이 칸을 정하고 시편은 그 칸을 채운다.

    **규격의 공칭 치수를 여기 복사해 두지 않는다.** 빈 칸은 규격에서 물려받아
    읽고, 여기 적힌 것은 **사람이 실제로 잰 값**뿐이다 — 둘을 섞으면 "이 값이
    잰 것인가 규격에서 온 것인가" 를 나중에 답할 수 없다."""

    input_units: Mapped[dict[str, str]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    registered_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id"), index=True, nullable=True
    )
    edit_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    """편집을 받은 부서(ADR 0035) — 등록자 말고 이 부서 사람도 고친다. 뜻은
    `Material.edit_workspace_id` 와 같다. 소속(`workspace_id`)은 권한이 아니다."""
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )


# --- 모델 파라미터 집합 (ADR 0029) -------------------------------------------
#
# **여럿이 한 벌이어야 뜻이 있는 값**이 사는 자리다 — Anand 9개·Prony 항·Ogden 계수.
# 값 하나짜리(항복강도·밀도)는 선언 물성이 담고, 묶음은 이쪽이 담는다.
#
# **여기 있는 이유**: 모듈끼리는 `models` 만 서로 본다(AGENTS.md). 적합 모듈이 카드에
# 실으려면 이 모델을 봐야 하는데, 별도 파일로 두었더니 경계 시험이 막았다 — 규칙이
# 맞다. FK 는 본질적으로 서로를 참조하므로 예외가 `models` 하나인 것이다.
#
# **왜 카드가 아니라 재료에 두나**(ADR 0029 D3): 카드에 바로 넣으면 ① 물성 탭에서
# 안 보이고 ② 논문마다 다른 벌을 나란히 못 두고 ③ 불변(파라미터)과 가변(카드)을
# 섞는다. 처리 결과가 남고 카드가 채택하는 것과 같은 모양이다(ADR 0007).
#
# **단위를 환산하지 않는다**: 문헌의 이 값들은 SI 가 아니라 그 항의 원래 단위다
# (h0 = 150000 MPa 이지 1.5e11 Pa 가 아니다). 대신 단위를 항마다 함께 적는다.

#: 어디서 왔나. 선언 물성의 출처 목록과 뜻을 맞춘다.
ORIGINS = ("catalog", "literature", "fitted", "manual")


class MaterialParameterSet(Base):
    """한 벌. **`A` 만 떼어 가면 뜻이 없으므로 이것이 최소 단위다.**"""

    __tablename__ = "material_parameter_sets"
    __table_args__ = (
        # 같은 재료에 같은 출처의 같은 벌을 두 번 담지 않는다. 논문이 다르면
        # `source_ref` 가 달라 둘 다 남는다 — **후보를 여럿 두는 것이 목적이다.**
        #
        # **출처 문헌 재료가 열쇠에 든다**(2026-11-15). 출처 이름(`set_id`)이 빈 벌은
        # `source_ref` 가 둘 다 "" 라, 다른 문헌 재료에서 받은 같은 모델의 벌이 서로를 조용히
        # 덮었다. 손으로 적은 벌(`catalog_material_id` 없음)끼리도 같은 규칙이어야 해서 NULL 을
        # 같은 값으로 본다(`nulls_not_distinct`).
        UniqueConstraint(
            "material_id",
            "model",
            "catalog_material_id",
            "source_ref",
            name="uq_material_parameter_sets",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    material_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("materials.id", ondelete="CASCADE"), index=True
    )

    model: Mapped[str] = mapped_column(String(80), index=True)
    """모델 이름 — `anand` · `prony` · `ogden`. 이것이 파라미터의 뜻을 정한다."""

    label: Mapped[str] = mapped_column(String(200))
    """사람에게 보일 이름 — 「Anand 점소성 상수」."""

    property_key: Mapped[str | None] = mapped_column(String(120), index=True)
    """어느 문헌 물성에서 왔나. **FK 를 안 건다** — 이관이 정의를 지웠다 넣으면
    함께 지워진다(`property_aliases` 와 같은 판단)."""

    origin: Mapped[str] = mapped_column(String(20), default="catalog")
    """`ORIGINS` 중 하나."""
    source_ref: Mapped[str] = mapped_column(String(200), default="")
    """출처를 가리키는 손잡이 — 문헌이면 `set_id`, 손으로 적었으면 사람이 준 이름.
    **같은 재료의 두 벌을 가르는 열쇠**라 빈 문자열도 값으로 쓴다."""
    catalog_material_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), index=True, nullable=True
    )
    """어느 **문헌 재료**에서 받아 왔나(2026-11-15). `source_ref` 와 함께 열쇠다 — 출처 이름이
    빈 벌끼리 문헌 재료가 다르면 다른 벌이다. 손으로 적은 벌 · 이 칸이 생기기 전의 줄은 비어
    있다. **FK 를 안 건다** — `property_key` 와 같은 판단(이관이 문헌 재료를 지웠다 넣는다)."""
    source_detail: Mapped[str | None] = mapped_column(Text)
    """어느 논문·데이터시트인가. 값만 있고 근거가 없으면 나중에 되짚을 수 없다."""
    quality_tier: Mapped[int | None] = mapped_column()

    terms: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    """`[{term, value, unit, text}]`. **단위를 항마다 든다** — 한 벌 안에서
    `1`·`1/s`·`MPa`·`K` 가 섞이기 때문이다."""

    notes: Mapped[str | None] = mapped_column(Text)

    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MaterialApprovalRequest(Base):
    """선언 값 **승인 요청** 한 번 — 자료 관리자에게 부탁한 기록(2026-10-16).

    부탁은 알림으로 가지만, 알림은 받는 사람마다 마지막 키 하나만 견줘서 사이에 다른
    요청이 끼면 같은 부탁이 다시 갔다(2026-10-15 의 한계). 카드는 코멘트로 하루 한 번을
    막는데 재료에는 적어 둘 자리가 없었다 — 여기가 그 자리다. 「승인 대기 값」 화면의
    「요청됨」 도 이것을 읽는다.

    상태가 아니다 — 큐도 아니다(ADR 0049 결정 5). 승인 여부는 값의 `approval` 이 말하고, 이
    줄은 「누가 언제 부탁했나」 만 남긴다.
    """

    __tablename__ = "material_approval_requests"

    id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    material_id: Mapped[uuid.UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("materials.id", ondelete="CASCADE"), index=True
    )
    pending: Mapped[int] = mapped_column(Integer)
    """부탁할 때 센 승인 대기 값 수(재료와 그 시료)."""
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    client: Mapped[str | None] = mapped_column(String(20), nullable=True)
    """사람이 아닌 길(`mcp` …)로 들어왔으면 그 이름 — 화면은 「AI(MCP) 경유」 로 적는다."""
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        # 요청한 사람 — 계정을 지우면 「알 수 없음」(SET NULL). 승계하지
        # 않는다(`dependents.AUTHORED`).
        PgUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
