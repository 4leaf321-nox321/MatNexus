"""다시 읽어 곡선이 바뀐 때 — 그 전의 처리 결과가 「낡음」 으로 보이게

Revision ID: a5d81c3e9f27 Revises: e7b2c4a9d150 Create Date: 2026-12-18

2026-12-18 기능 점검: 「다시 읽기」 로 곡선이 바뀌어도(단위를 고친 프로파일 등) 그 전에 채택한
결과 · 카드 · 통계에 「낡음」 표시가 없었다 — 낡음 판정(`shared/result_staleness`)은 원본
교체(`source_replaced_at`)만 봤다. 다시 읽어 곡선 **값이** 바뀌면 시험에 그때를 남긴다.

지난 다시 읽기는 채우지 않는다. 옛 곡선 파일이 같은 이름으로 덮여 값이 바뀌었는지 가릴 수 없다 —
「다시 쓰였다」 만으로 찍으면 같은 것을 다시 읽은 시험까지 낡았다고 말한다.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a5d81c3e9f27"
down_revision: str | Sequence[str] | None = "e7b2c4a9d150"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "test_runs", sa.Column("curves_changed_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("test_runs", "curves_changed_at")
