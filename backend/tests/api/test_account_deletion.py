"""계정 삭제와 자료 승계.

**행을 지우지 않는다.** 그 사람이 등록한 자료의 소유자 참조가 살아 있어야
"누가 만든 데이터인가"를 잃지 않는다(구조결정 4). 소유권만 넘긴다.

지금은 승계할 자료 테이블이 아직 없다(Phase 2). 그래서 여기서 검증하는 것은
**형태**다 — 소유 컬럼 이름 규약을 따르는 테이블이 생기면 코드 수정 없이 승계
대상이 되는가.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import Column, ForeignKey, String, Table
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable, DropTable

from app.database import Base
from app.modules.accounts.models import User
from app.modules.auth import security
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.shared.dependents import transfer_ownership


def make_user(db: Session, email: str, workspace: Workspace, role: str = "member") -> User:
    user = User(
        email=email,
        password_hash=security.hash_password("member-password-1"),
        display_name=email,
        status="active",
        home_workspace_id=workspace.id,
    )
    db.add(user)
    db.flush()
    db.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role=role))
    db.commit()
    return user


def test_delete_keeps_the_row_and_cuts_access(
    client: TestClient, db: Session, workspace: Workspace, admin_headers: dict[str, str]
) -> None:
    user = make_user(db, "hong", workspace)

    response = client.request(
        "DELETE", f"/api/accounts/{user.id}", json={}, headers=admin_headers
    )
    assert response.status_code == 200

    db.refresh(user)
    assert user.deleted_at is not None  # 행은 남는다
    assert user.status == "suspended"
    assert user.home_workspace_id is None

    # 아이디는 풀린다 — 옛 아이디로는 계정 자체가 없다(401). 재입사자가 같은 아이디로
    # 가입할 수 있어야 해서다(2026-09-18). 원래 아이디는 앞에 그대로 남는다.
    assert user.email.startswith("hong#deleted-")
    login = client.post(
        "/api/auth/login", json={"email": "hong", "password": "member-password-1"}
    )
    assert login.status_code == 401


def test_deleted_account_is_listed_apart_and_cannot_be_revived(
    client: TestClient, db: Session, workspace: Workspace, admin_headers: dict[str, str]
) -> None:
    """삭제는 정지가 아니다 — 「정지」 목록에 섞여 「활성화」 로 되살아났다(2026-09-18)."""
    user = make_user(db, "hong", workspace)
    client.request("DELETE", f"/api/accounts/{user.id}", json={}, headers=admin_headers)

    everyone = client.get("/api/accounts", headers=admin_headers).json()["items"]
    assert all(item["id"] != str(user.id) for item in everyone)
    suspended = client.get("/api/accounts?status=suspended", headers=admin_headers).json()[
        "items"
    ]
    assert all(item["id"] != str(user.id) for item in suspended)
    deleted = client.get("/api/accounts?status=deleted", headers=admin_headers).json()["items"]
    assert [item["id"] for item in deleted] == [str(user.id)]
    assert deleted[0]["deleted_at"] is not None

    revived = client.post(f"/api/accounts/{user.id}/activate", headers=admin_headers)
    assert revived.status_code == 409
    assert revived.json()["error"]["code"] == "MNX-ACCOUNTS-0009"


def test_freed_id_can_sign_up_again(
    client: TestClient, db: Session, workspace: Workspace, admin_headers: dict[str, str]
) -> None:
    user = make_user(db, "hong@samsung.com", workspace)
    client.request("DELETE", f"/api/accounts/{user.id}", json={}, headers=admin_headers)
    again = client.post(
        "/api/accounts/signup",
        json={
            "email": "hong@samsung.com",
            "password": "applicant-password-1",
            "display_name": "홍길동",
            "workspace_slug": workspace.slug,
        },
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] != str(user.id)


def test_delete_removes_memberships(
    client: TestClient, db: Session, workspace: Workspace, admin_headers: dict[str, str]
) -> None:
    """멤버십을 남기면 부서 멤버 목록에 지워진 계정이 계속 뜬다."""
    user = make_user(db, "hong", workspace)
    before = client.get(f"/api/workspaces/{workspace.slug}/members", headers=admin_headers)
    assert len(before.json()) == 2

    client.request("DELETE", f"/api/accounts/{user.id}", json={}, headers=admin_headers)

    after = client.get(f"/api/workspaces/{workspace.slug}/members", headers=admin_headers)
    assert [m["email"] for m in after.json()] == ["admin"]


def test_cannot_delete_last_manager_of_a_workspace(
    client: TestClient, db: Session, admin_headers: dict[str, str]
) -> None:
    other = Workspace(slug="polymer", name="고분자팀")
    db.add(other)
    db.flush()
    boss = make_user(db, "boss", other, role="manager")

    response = client.request(
        "DELETE", f"/api/accounts/{boss.id}", json={}, headers=admin_headers
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "MNX-ACCOUNTS-0013"
    # 부서 이름을 알려 줘야 관리자가 어디를 손봐야 할지 안다.
    assert "고분자팀" in response.json()["error"]["message"]


def test_cannot_delete_self_or_last_system_admin(
    client: TestClient, admin: User, admin_headers: dict[str, str]
) -> None:
    response = client.request(
        "DELETE", f"/api/accounts/{admin.id}", json={}, headers=admin_headers
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "MNX-ACCOUNTS-0006"


def test_dependents_preview_lists_what_is_attached(
    client: TestClient, db: Session, workspace: Workspace, admin_headers: dict[str, str]
) -> None:
    user = make_user(db, "hong", workspace)
    client.post("/api/auth/login", json={"email": "hong", "password": "member-password-1"})

    response = client.get(f"/api/accounts/{user.id}/dependents", headers=admin_headers)
    assert response.status_code == 200
    tables = {row["table"]: row for row in response.json()}
    assert tables["workspace_members"]["count"] == 1
    assert tables["workspace_members"]["label"] == "부서 멤버십"
    assert tables["refresh_tokens"]["count"] == 1


def test_ownership_transfer_follows_the_column_name_convention(db: Session) -> None:
    """소유 컬럼 이름을 쓰는 테이블이 생기면 코드 수정 없이 승계 대상이 된다.

    Phase 2의 시험·곡선 테이블이 이 규약을 따르면 승계 함수를 손대지 않아도 된다.
    RA 는 참조 목록을 하드코딩해 두었다가 새 테이블을 놓쳐 장애를 겪었다.
    """
    workspace = Workspace(slug="metal", name="금속재료팀")
    db.add(workspace)
    db.flush()
    leaver = make_user(db, "leaver", workspace)
    successor = make_user(db, "successor", workspace)

    # 아직 없는 미래 테이블을 흉내 낸다 — 규약만으로 편입되는지 보기 위해서다.
    #
    # **DDL 을 세션의 연결에서 실행한다.** 별도 연결(`create_all(engine)`)로 만들면,
    # 세션이 연 트랜잭션과 서로 잠금을 기다리다 영원히 멈춘다(실측: 테스트가 7분을
    # 넘겨 강제 종료됐고, 남은 테이블이 이후 실행까지 막았다).
    samples = Table(
        "sample_records",
        Base.metadata,
        Column("id", PgUUID(as_uuid=True), primary_key=True),
        Column("owner_id", PgUUID(as_uuid=True), ForeignKey("users.id")),
        Column("name", String(50)),
    )
    try:
        db.execute(CreateTable(samples))
        db.execute(
            samples.insert(), [{"id": uuid.uuid4(), "owner_id": leaver.id, "name": "인장-01"}]
        )

        moved = transfer_ownership(db, table="users", from_pk=leaver.id, to_pk=successor.id)

        assert [(ref.table, ref.column, ref.count) for ref in moved] == [
            ("sample_records", "owner_id", 1)
        ]
        owner = db.execute(samples.select()).first()
        assert owner is not None and owner.owner_id == successor.id
    finally:
        db.execute(DropTable(samples, if_exists=True))
        db.commit()
        Base.metadata.remove(samples)


def test_쓴_사람_칸은_승계하지_않고_계정을_지우면_비운다(db: Session) -> None:
    """2026-11-28 전반 점검: 승계가 이름 규약으로 `created_by_id` 를 전부 넘겨, 지운 사람의
    카드 코멘트 · VOC · 승인 요청이 승계자의 말이 됐다(승계자가 지울 수도 있었다). 그 칸은
    넘기지 않고, 외래키가 SET NULL 이라 계정을 지우면 「알 수 없음」 이 된다 — 규칙이 없으면
    남은 참조가 삭제를 막는다."""
    import app.all_models  # noqa: F401
    from app.modules.voc.models import VocItem
    from app.shared.dependents import AUTHORED

    for table, column in AUTHORED:
        (fk,) = Base.metadata.tables[table].c[column].foreign_keys
        assert fk.ondelete == "SET NULL", (table, column)

    workspace = Workspace(slug="author", name="작성자팀")
    db.add(workspace)
    db.flush()
    leaver = make_user(db, "leaver2", workspace)
    successor = make_user(db, "successor2", workspace)
    item = VocItem(
        title="화면이 안 바뀝니다", body="저장 뒤에도 옛 값", created_by_id=leaver.id
    )
    db.add(item)
    db.commit()

    moved = transfer_ownership(db, table="users", from_pk=leaver.id, to_pk=successor.id)
    assert ("voc_items", "created_by_id") not in {(ref.table, ref.column) for ref in moved}
    db.refresh(item)
    assert item.created_by_id == leaver.id
    db.rollback()
