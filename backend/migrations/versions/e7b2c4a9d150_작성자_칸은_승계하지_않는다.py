"""작성자 칸은 승계하지 않는다 — 계정을 지우면 남의 코멘트 · 승인 요청의 「쓴 사람」 이 바뀌던 것

Revision ID: e7b2c4a9d150 Revises: d4a8c2e61b37 Create Date: 2026-11-28

2026-11-28 전반 점검: 계정 삭제 승계(`shared/dependents.transfer_ownership`)가 이름 규약으로
`created_by_id` 칸을 전부 넘겨, 카드 코멘트 · VOC · 선언 값 승인 요청의 「쓴 사람」 까지 승계자로
바뀌었다 — 지운 사람의 말이 승계자의 말로 보이고, 승계자가 그것을 지울 수 있었다. 그 셋은 이제
넘기지 않는다(`dependents.AUTHORED`). 넘기지 않으면 계정을 지울 때 참조가 남으므로, 규칙이 없던 둘의
외래키를 `SET NULL` 로 바꾼다(VOC 는 이미 그렇다) — 쓴 사람은 「알 수 없음」 이 된다.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e7b2c4a9d150"
down_revision: str | Sequence[str] | None = "d4a8c2e61b37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: 규칙이 없던(NO ACTION) 작성자 외래키 — 표 이름.
TABLES = ("property_card_remarks", "material_approval_requests")


def _replace(table: str, ondelete: str | None) -> None:
    name = f"fk_{table}_created_by_id_users"
    op.drop_constraint(name, table, type_="foreignkey")
    op.create_foreign_key(name, table, "users", ["created_by_id"], ["id"], ondelete=ondelete)


def upgrade() -> None:
    for table in TABLES:
        _replace(table, "SET NULL")


def downgrade() -> None:
    for table in TABLES:
        _replace(table, None)
