"""측정 의뢰 — 판정과 셈. 라우트는 얇다.

여기 있는 것: 누가 보는가 · 어느 쪽인가 · 어디로 옮길 수 있는가 · 진행률 · 항목
만들기 · 알림. 라우트가 규칙을 들고 있으면 같은 판정이 목록과 상세에서 두 벌이 된다.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.jobs import kinds, queue
from app.modules.accounts.models import User
from app.modules.commissions.models import (
    AUTHOR_MOVES,
    DELIVERABLE_CURVES,
    LAB_MOVES,
    LINKABLE,
    NOTE_REQUIRED,
    PRIORITIES,
    STATUS_LABELS,
    STATUSES,
    Commission,
    CommissionEvent,
    CommissionItem,
)
from app.modules.commissions.schemas import CommissionItemIn
from app.modules.fitting.models import PropertyCard
from app.modules.materials.models import Material, Sample, Specimen
from app.modules.tests.models import TestRun, TestType
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.shared import commission_due, conditions, permissions
from app.shared.commission_due import due_soon
from app.shared.errors import AppError, Forbidden, NotFound
from matcore import cards

#: 옮기는 단추에 적을 말. 상태 이름만 적으면 「접수」 가 지금 상태인지 갈 곳인지 안 갈린다.
MOVE_LABELS: dict[str, str] = {
    "draft": "작성 중으로 되돌림",
    "submitted": "의뢰",
    "accepted": "접수",
    "in_progress": "시험 시작",
    "on_hold": "보류",
    "delivered": "결과 전달",
    "closed": "확인하고 완료",
    "rejected": "반려",
}


def _now() -> datetime:
    return datetime.now(UTC)


# --- 누가 보는가 ------------------------------------------------------------------


def visible(db: Session, user: User) -> Select[tuple[Commission]]:
    """**낸 것은 전원이 본다.** 작성 중은 낸 사람만(ADR 0035 3단계).

    전에는 낸 부서·받는 부서 멤버만 봤다 — 두 부서 사이의 약속이라 제3부서가 볼
    것이 아니라는 판단이었다. 그런데 그 판정이 움직이는 권한과 한 자리여서, 「이
    시료를 누가 재 달라고 했나」 를 옆 부서가 물을 길이 없었다. **움직이고 말을
    보태는 것은 여전히 두 쪽이다**(`side_of`·`can_comment`).
    """
    # 규칙은 `shared/permissions.visible_commissions` 한 곳 — 그래프·홈 요약이 같은 것을 쓴다.
    return permissions.visible_commissions(db, user)


def get(db: Session, user: User, commission_id: uuid.UUID) -> Commission:
    item = db.scalar(visible(db, user).where(Commission.id == commission_id))
    if item is None:
        raise NotFound("MNX-COMMISSIONS-0001", "의뢰를 찾을 수 없습니다.")
    return item


def side_of(db: Session, item: Commission, user: User) -> str:
    """이 사람은 이 건에서 어느 쪽인가 — `requester` · `lab` · `both` · `viewer`."""
    mine = set(permissions.my_workspace_ids(db, user))
    requester = item.requester_workspace_id in mine or item.created_by_id == user.id
    lab = item.lab_workspace_id in mine
    if requester and lab:
        return "both"
    if requester:
        return "requester"
    if lab:
        return "lab"
    return "viewer"


def can_comment(side: str, user: User) -> bool:
    """말을 보탤 수 있는가 — **낸 쪽과 받는 쪽**(시스템 관리자는 막힌 건을 푸는 사람).

    보기를 전원에게 열면서 떼었다. 전에는 보는 사람이 곧 두 쪽이라 「보면 말한다」
    였다 — 그대로 두면 제3부서의 말이 두 부서의 약속 한가운데 끼어든다.
    """
    return user.is_system_admin or side != "viewer"


def is_lab_side(side: str, user: User) -> bool:
    """받는 쪽으로 행동할 수 있는가. 시스템 관리자는 언제나 — 막힌 건을 푸는 사람이다."""
    return user.is_system_admin or side in ("lab", "both")


def moves(item: Commission, side: str, user: User) -> list[str]:
    """이 사람이 지금 옮길 수 있는 상태. 받는 쪽 것에 낸 사람 것을 더한다."""
    allowed: list[str] = []
    if is_lab_side(side, user):
        allowed.extend(LAB_MOVES.get(item.status, ()))
    if item.created_by_id == user.id or user.is_system_admin:
        allowed.extend(one for one in AUTHOR_MOVES.get(item.status, ()) if one not in allowed)
    return allowed


def can_edit(item: Commission, user: User) -> bool:
    """제목·목적·항목을 고칠 수 있는가 — 낸 사람이 작성 중·접수 대기일 때. 접수된 뒤에
    항목이 바뀌면 받는 쪽이 다른 일을 하고 있는 셈이다 — 그때는 말을 보탠다."""
    if item.status not in ("draft", "submitted"):
        return False
    return user.is_system_admin or item.created_by_id == user.id


def can_link(item: Commission, side: str, user: User) -> bool:
    return is_lab_side(side, user) and item.status in LINKABLE


# --- 진행률 -------------------------------------------------------------------------


def progress(
    db: Session, commission_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int, int]]:
    """건마다 (의뢰 수, 붙은 시험, 채택된 시험). **한 번에 센다** — 목록이 N+1 이 되지 않게."""
    if not commission_ids:
        return {}
    out: dict[uuid.UUID, tuple[int, int, int]] = {one: (0, 0, 0) for one in commission_ids}
    for commission_id, total in db.execute(
        select(CommissionItem.commission_id, func.coalesce(func.sum(CommissionItem.count), 0))
        .where(CommissionItem.commission_id.in_(commission_ids))
        .group_by(CommissionItem.commission_id)
    ).all():
        out[commission_id] = (int(total), 0, 0)
    for commission_id, linked, done in db.execute(
        select(
            CommissionItem.commission_id,
            func.count(TestRun.id),
            func.count(TestRun.adopted_result_id),
        )
        .join(TestRun, TestRun.commission_item_id == CommissionItem.id)
        .where(CommissionItem.commission_id.in_(commission_ids), TestRun.deleted_at.is_(None))
        .group_by(CommissionItem.commission_id)
    ).all():
        total = out[commission_id][0]
        out[commission_id] = (total, int(linked), int(done))
    return out


def linked_runs(db: Session, item_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[TestRun]]:
    if not item_ids:
        return {}
    out: dict[uuid.UUID, list[TestRun]] = {one: [] for one in item_ids}
    for run in db.scalars(
        select(TestRun)
        .where(TestRun.commission_item_id.in_(item_ids), TestRun.deleted_at.is_(None))
        .order_by(TestRun.created_at)
    ):
        assert run.commission_item_id is not None
        out[run.commission_item_id].append(run)
    return out


def item_cards(
    db: Session, linked: dict[uuid.UUID, list[TestRun]]
) -> dict[uuid.UUID, list[PropertyCard]]:
    """항목 → **그 항목에 붙은 시험으로 만든 카드**(최근 것부터).

    카드는 쓴 시험을 근거로 든다(`source.test_run_ids`). 같은 재료의 카드라도 이 항목의 시험을
    안 쓴 것은 이 의뢰의 결과가 아니다 — 재료로만 고르면 의뢰 전에 있던 카드가 「받았다」 로
    읽힌다.
    """
    wanted = sorted({str(run.id) for runs in linked.values() for run in runs})
    if not wanted:
        return {}
    cards = list(
        db.scalars(
            select(PropertyCard)
            .where(PropertyCard.source["test_run_ids"].has_any(postgresql.array(wanted)))
            .order_by(PropertyCard.created_at.desc())
        )
    )
    made: dict[uuid.UUID, list[PropertyCard]] = {}
    for item_id, runs in linked.items():
        mine = {str(run.id) for run in runs}
        hits = [
            card
            for card in cards
            if mine & {str(one) for one in (card.source or {}).get("test_run_ids") or []}
        ]
        if hits:
            made[item_id] = hits
    return made


def candidate_runs(
    db: Session, item: Commission, items: list[CommissionItem]
) -> dict[uuid.UUID, list[TestRun]]:
    """항목에 붙일 수 있는 시험 — 같은 시료, 같은 시험 종류, 아직 아무 항목에도 안 붙은 것."""
    if not items or item.sample_id is None:
        return {}
    by_type: dict[uuid.UUID, list[uuid.UUID]] = {}
    for one in items:
        if one.test_type_id is not None:
            by_type.setdefault(one.test_type_id, []).append(one.id)
    if not by_type:
        return {one.id: [] for one in items}
    runs = list(
        db.scalars(
            select(TestRun)
            .join(Specimen, Specimen.id == TestRun.specimen_id)
            .where(
                Specimen.sample_id == item.sample_id,
                Specimen.deleted_at.is_(None),
                TestRun.deleted_at.is_(None),
                TestRun.commission_item_id.is_(None),
                TestRun.test_type_id.in_(list(by_type)),
            )
            .order_by(TestRun.created_at.desc())
        )
    )
    out: dict[uuid.UUID, list[TestRun]] = {one.id: [] for one in items}
    for run in runs:
        for item_id in by_type.get(run.test_type_id, []):
            out[item_id].append(run)
    return out


# --- 만들기·고치기 ----------------------------------------------------------------


def lab_workspace(db: Session, slug: str) -> Workspace:
    workspace = db.scalar(select(Workspace).where(Workspace.slug == slug))
    if workspace is None or not workspace.is_active:
        raise NotFound("MNX-COMMISSIONS-0002", f"받는 부서를 찾을 수 없습니다: {slug}")
    return workspace


def requester_workspace(db: Session, user: User) -> Workspace:
    """낸 부서 = 낸 사람의 소속 부서."""
    if user.home_workspace_id is None:
        raise AppError(
            "MNX-COMMISSIONS-0003",
            "소속 부서가 없습니다. 관리자에게 부서 지정을 요청하세요.",
            status=422,
        )
    workspace = db.get(Workspace, user.home_workspace_id)
    if workspace is None:
        raise NotFound("MNX-COMMISSIONS-0003", "소속 부서를 찾을 수 없습니다.")
    return workspace


def visible_sample(db: Session, user: User, sample_id: uuid.UUID) -> Sample:
    """볼 수 있는 시료 하나 — 재료의 가시 범위를 따른다."""
    sample = db.scalar(
        select(Sample).where(
            Sample.id == sample_id,
            Sample.deleted_at.is_(None),
            Sample.material_id.in_(permissions.visible_material_ids(db, user)),
        )
    )
    if sample is None:
        raise NotFound("MNX-COMMISSIONS-0004", "시료를 찾을 수 없습니다.")
    return sample


def check_priority(priority: str) -> str:
    if priority not in PRIORITIES:
        raise AppError("MNX-COMMISSIONS-0005", "허용되지 않는 우선순위입니다.", status=422)
    return priority


def _deliverable_keys() -> set[str]:
    cards.load_builtin()
    return {spec.key for spec in cards.list_blocks()} | {DELIVERABLE_CURVES}


def visible_test_type(db: Session, key: str) -> TestType:
    """의뢰에 적을 수 있는 시험 종류 — 살아 있고 쓰는 것. **부서를 안 가린다**(ADR 0035):
    받는 부서의 종류로 재 달라고 하는 것이 의뢰의 흔한 모양이다."""
    test_type = db.scalar(
        select(TestType).where(
            TestType.key == key,
            TestType.deleted_at.is_(None),
            TestType.is_active.is_(True),
        )
    )
    if test_type is None:
        raise NotFound("MNX-COMMISSIONS-0006", f"시험 종류를 찾을 수 없습니다: {key}")
    return test_type


def can_resolve(item: Commission, side: str, user: User) -> bool:
    """시료를 잇거나 항목의 종류를 정할 수 있는가 — 받는 쪽, 접수 뒤·완료 전. 낸 사람은
    접수 전이면 편집으로 고친다(`can_edit`)."""
    return is_lab_side(side, user) and item.status not in ("draft", "closed", "rejected")


def build_items(
    db: Session, user: User, commission_id: uuid.UUID, payload: list[CommissionItemIn]
) -> list[CommissionItem]:
    """항목 입력을 행으로. 조건은 시험 등록과 **같은 규칙**으로 SI 가 된다."""
    allowed_deliverables = _deliverable_keys()
    made: list[CommissionItem] = []
    for position, one in enumerate(payload):
        key = (one.test_type_key or "").strip()
        test_type: TestType | None = None
        values: dict[str, Any] = {}
        input_units: dict[str, str] = {}
        if key:
            test_type = visible_test_type(db, key)
            values, input_units = conditions.normalize_conditions(
                db, test_type, dict(one.conditions), dict(one.condition_units)
            )
        # 아니면 종류 미정 — 「무엇을 재는지」 만 있다. 조건은 종류가 정해진 뒤 그 칸으로.
        if one.deliverable and one.deliverable not in allowed_deliverables:
            raise AppError(
                "MNX-COMMISSIONS-0007",
                f"받을 것을 알 수 없습니다: {one.deliverable} — 카드 블록 키 또는 "
                f"'{DELIVERABLE_CURVES}'.",
                status=422,
            )
        orientations = [text.strip() for text in one.orientations if text and text.strip()]
        made.append(
            CommissionItem(
                commission_id=commission_id,
                position=position,
                test_type_id=test_type.id if test_type is not None else None,
                property_hint=(one.property_hint or "").strip() or None,
                conditions=values,
                input_units=input_units,
                orientations=orientations,
                count=one.count,
                deliverable=one.deliverable or None,
                note=(one.note or "").strip() or None,
            )
        )
    return made


def replace_items(
    db: Session, user: User, item: Commission, payload: list[CommissionItemIn]
) -> None:
    """항목 전부를 갈아 넣는다. 시험이 이미 붙은 항목은 못 지운다 — 붙은 시험의 연결이
    조용히 풀린다. 작성 중·접수 대기에서만 부르므로 실제로는 안 붙어 있다."""
    existing = list(
        db.scalars(select(CommissionItem).where(CommissionItem.commission_id == item.id))
    )
    linked = linked_runs(db, [one.id for one in existing])
    if any(linked.get(one.id) for one in existing):
        raise AppError(
            "MNX-COMMISSIONS-0008",
            "시험이 붙은 항목은 고칠 수 없습니다 — 먼저 시험 연결을 푸세요.",
            status=422,
        )
    for one in existing:
        db.delete(one)
    db.flush()
    for row in build_items(db, user, item.id, payload):
        db.add(row)
    db.flush()


# --- 상태 -----------------------------------------------------------------------------


def note_required(target: str) -> bool:
    return target in NOTE_REQUIRED


def check_target(item: Commission, target: str, allowed: list[str]) -> None:
    if target not in STATUSES:
        raise AppError("MNX-COMMISSIONS-0009", "허용되지 않는 상태입니다.", status=422)
    if target == item.status:
        raise AppError(
            "MNX-COMMISSIONS-0010",
            f"이미 '{STATUS_LABELS[target]}' 상태입니다. 말만 보태려면 상태를 비우세요.",
            status=422,
        )
    if target not in allowed:
        raise Forbidden(
            "MNX-COMMISSIONS-0011",
            f"'{STATUS_LABELS[item.status]}' 에서 '{STATUS_LABELS[target]}' 로 "
            "옮길 수 없습니다"
            + (
                " — 지금 갈 수 있는 곳: "
                + ", ".join(STATUS_LABELS[one] for one in allowed)
                + "."
                if allowed
                else "."
            ),
        )


def check_deliverable(db: Session, item: Commission) -> None:
    """「결과 전달」 은 **항목마다 채택된 결과가 하나는 있어야** 한다. 없는 항목이 있으면
    무엇을 전달했다는 것인지 없다 — 그 항목을 못 하게 됐으면 말을 남기고 보류·반려로."""
    rows = list(
        db.scalars(select(CommissionItem).where(CommissionItem.commission_id == item.id))
    )
    linked = linked_runs(db, [one.id for one in rows])
    missing = [
        one
        for one in rows
        if not any(run.adopted_result_id is not None for run in linked.get(one.id, []))
    ]
    if missing:
        raise AppError(
            "MNX-COMMISSIONS-0012",
            f"채택된 결과가 없는 항목이 {len(missing)}건 있습니다 — "
            f"{', '.join(f'{one.position + 1}번' for one in missing)}. "
            "시험을 붙이고 결과를 채택한 뒤 전달하세요.",
            status=422,
        )


def move(
    db: Session,
    item: Commission,
    *,
    actor: User,
    target: str | None,
    note: str | None,
) -> CommissionEvent:
    """상태를 옮기거나 말을 보탠다. 이벤트를 남기고 상태 열을 맞춘다. commit 은 부르는 쪽."""
    now = _now()
    event = CommissionEvent(
        commission_id=item.id,
        at=now,
        by_id=actor.id,
        from_status=item.status,
        to_status=target or item.status,
        note=note,
    )
    db.add(event)
    db.flush()
    if target is not None:
        item.status = target
        item.status_at = now
        item.status_by_id = actor.id
    return event


def auto_start(db: Session, item: Commission, *, actor: User) -> None:
    """시험이 붙으면 「접수」 는 저절로 「시험 중」 이 된다 — 그것이 시험 중이라는 뜻이다."""
    if item.status == "accepted":
        move(db, item, actor=actor, target="in_progress", note="시험이 붙어 저절로 옮김")


def change_lab(db: Session, item: Commission, lab: Workspace, *, actor: User) -> None:
    """받는 부서를 바꾼다 — 담당자를 비우고, 이력에 남기고, 낸 건이면 새 부서에 알린다
    (2026-12-22, 기능 점검 E2).

    전에는 칸만 바뀌어 옛 부서의 담당자가 남았고(기한 알림이 그 사람에게만 갔다), 새 부서
    관리자는 의뢰가 온 줄 몰랐고, 이력에는 아무것도 없었다.
    """
    if lab.id == item.lab_workspace_id:
        return
    before = db.get(Workspace, item.lab_workspace_id)
    item.lab_workspace_id = lab.id
    item.assignee_id = None
    move(
        db,
        item,
        actor=actor,
        target=None,
        note=f"받는 부서를 바꿨습니다: {before.name if before else '알 수 없음'} → {lab.name}",
    )
    if item.status == "submitted":
        notify_submitted(db, item, actor)


def release_runs(db: Session, item: Commission, *, actor: User) -> int:
    """반려 뒤 다시 낸 건의 시험 연결을 푼다 — 시험은 남는다(2026-12-22, 기능 점검 E1).

    다시 내면 접수부터 다시다. 낸 사람은 항목을 고칠 수 있는데(작성 중 · 접수 대기), 반려 전에
    붙은 시험이 남아 항목 저장이 늘 거절됐고(MNX-COMMISSIONS-0008), 연결 풀기는 접수 뒤에만
    돼서 낸 사람은 못 풀었다. 그 시험은 다른 의뢰에도 못 붙었다(0025). 받는 쪽이 다시
    접수하면 새로 붙인다 — 무엇을 풀었는지 이력에 남긴다.
    """
    rows = db.scalars(select(CommissionItem.id).where(CommissionItem.commission_id == item.id))
    runs = [run for found in linked_runs(db, list(rows)).values() for run in found]
    if not runs:
        return 0
    for run in runs:
        run.commission_item_id = None
    names = ", ".join(run.record_name for run in runs[:10]) + (" …" if len(runs) > 10 else "")
    move(
        db,
        item,
        actor=actor,
        target=None,
        note=f"반려 전에 붙은 시험 {len(runs)}건의 연결을 풀었습니다 — 다시 접수하면 새로 "
        f"붙입니다(시험은 남습니다): {names}",
    )
    return len(runs)


# --- 알림 -------------------------------------------------------------------------------


def notify_submitted(db: Session, item: Commission, actor: User) -> None:
    """받는 부서 관리자에게. 알림 모듈의 함수는 못 부르므로 큐에 직접 넣는다(`kinds`)."""
    managers = db.scalars(
        select(WorkspaceMember.user_id).where(
            WorkspaceMember.workspace_id == item.lab_workspace_id,
            WorkspaceMember.role == "manager",
        )
    )
    for user_id in managers:
        if user_id == actor.id:
            continue
        queue.enqueue(
            db,
            kind=kinds.NOTIFY_DELIVER,
            payload={
                "event_kind": "commission.submitted",
                # 받는 부서가 바뀌면 새 부서에 다시 — 키에 부서를 넣는다(E2).
                "key": f"commission:{item.id}:submitted:{item.lab_workspace_id}:"
                f"{item.status_at.isoformat()}",
                "title": f"새 측정 의뢰 #{item.seq}: {item.title}",
                "body": f"{actor.display_name} 님이 냈습니다.",
                "link": f"/commissions/{item.id}",
                "to_user_id": str(user_id),
            },
        )


def notify_changed(
    db: Session,
    item: Commission,
    event: CommissionEvent,
    actor: User,
    previous_handler: uuid.UUID | None,
) -> None:
    """이 건이 움직였다고 **상대에게** 알린다 — 자기가 한 일을 자기에게 알리지 않는다.

    남이 움직이면 낸 사람에게. 낸 사람이 움직이면 담당자에게, 담당자가 없으면 마지막
    으로 다룬 사람에게. 받을 사람이 없으면 조용히 넘어간다.
    """
    if actor.id != item.created_by_id:
        to_user = item.created_by_id
    elif item.assignee_id is not None and item.assignee_id != actor.id:
        to_user = item.assignee_id
    elif previous_handler is not None and previous_handler != actor.id:
        to_user = previous_handler
    else:
        return
    if to_user is None:
        return
    moved = event.from_status != event.to_status
    what = (
        f"{STATUS_LABELS[event.from_status or event.to_status]} → "
        f"{STATUS_LABELS[event.to_status]}"
        if moved
        else "말을 보탰습니다"
    )
    queue.enqueue(
        db,
        kind=kinds.NOTIFY_DELIVER,
        payload={
            "event_kind": "commission.changed",
            "key": f"commission:{item.id}:{event.id}",
            "title": f"측정 의뢰 #{item.seq} {what}",
            "body": f"{actor.display_name}: {event.note}"
            if event.note
            else actor.display_name,
            "link": f"/commissions/{item.id}",
            "to_user_id": str(to_user),
        },
    )


# 「기한이 다가온 의뢰를 누가 봐야 하나」 는 공용 규칙이다(`shared/commission_due`) — 알림
# (`notify_due_soon`)과 홈의 「기한 임박」 이 같은 줄을 센다(2026-10-03).


def due_phrase(item: Commission, *, today: date) -> str:
    """「내일까지」·「3일 지났습니다」 — **날짜를 그대로 보이지 않는다.**

    `2026-09-20` 을 읽고 오늘이 며칠인지 세는 것은 읽는 사람의 일이 아니다.
    """
    assert item.due_on is not None
    days = (item.due_on - today).days
    if days < 0:
        return f"기한 {-days}일 지남"
    return {0: "오늘까지", 1: "내일까지"}.get(days, f"{days}일 남음")


def notify_due_soon(db: Session, *, today: date | None = None) -> int:
    """하루 한 번. 사람마다 **한 통**으로 묶어 보낸다. 보낸 사람 수를 돌려준다.

    건마다 보내면 기한이 몰린 날 알림이 다섯 통 오고, 그 다음부터 이 알림은 안
    읽힌다. 키에 날짜가 들어가므로 같은 날 두 번 돌아도 한 통이다.

    **커밋은 부르는 쪽이 한다** — 다른 알림과 같은 규칙이다.
    """
    day = today or commission_due.today()
    found = due_soon(db, today=day)
    for user_id, items in found.items():
        first = items[0]
        if len(items) == 1:
            title = f"측정 의뢰 #{first.seq} {due_phrase(first, today=day)}"
            body = first.title
            link = f"/commissions/{first.id}"
        else:
            title = f"기한이 다가온 측정 의뢰 {len(items)}건"
            body = " · ".join(
                f"#{one.seq} {one.title} ({due_phrase(one, today=day)})" for one in items[:5]
            )
            link = "/commissions?scope=received"
        queue.enqueue(
            db,
            kind=kinds.NOTIFY_DELIVER,
            payload={
                "event_kind": "commission.due_soon",
                # 하루 한 사람당 하나. 워커가 두 번 돌아도, 하루에 열 번 켜져도.
                "key": f"commission:due:{user_id}:{day.isoformat()}",
                "title": title,
                "body": body,
                "link": link,
                "to_user_id": str(user_id),
            },
        )
    return len(found)


# --- 이름 -------------------------------------------------------------------------------


def names(db: Session, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {one for one in ids if one is not None}
    if not wanted:
        return {}
    rows = db.execute(select(User.id, User.display_name).where(User.id.in_(wanted))).all()
    return {row.id: row.display_name for row in rows}


def workspaces(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, Workspace]:
    if not ids:
        return {}
    return {one.id: one for one in db.scalars(select(Workspace).where(Workspace.id.in_(ids)))}


def samples(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, tuple[Sample, Material]]:
    if not ids:
        return {}
    rows = db.execute(
        select(Sample, Material)
        .join(Material, Material.id == Sample.material_id)
        .where(Sample.id.in_(ids))
    ).all()
    return {row.Sample.id: (row.Sample, row.Material) for row in rows}


def lab_members(db: Session, workspace_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
    rows = db.execute(
        select(User.id, User.display_name)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .where(WorkspaceMember.workspace_id == workspace_id, User.status == "active")
        .order_by(User.display_name)
    ).all()
    return [(row.id, row.display_name) for row in rows]


def spoken_by_others(db: Session, items: list[Commission]) -> set[uuid.UUID]:
    """낸 사람 아닌 누군가가 말을 남긴 건. **한 번에** 센다 — 목록이 N+1 이 되지 않게."""
    if not items:
        return set()
    by_item = {one.id: one.created_by_id for one in items}
    out: set[uuid.UUID] = set()
    for commission_id, by_id in db.execute(
        select(CommissionEvent.commission_id, CommissionEvent.by_id)
        .where(CommissionEvent.commission_id.in_(list(by_item)))
        .distinct()
    ).all():
        if by_id != by_item.get(commission_id):
            out.add(commission_id)
    return out


def can_delete(item: Commission, user: User, *, others_spoke: bool) -> bool:
    """지울 수 있는가.

    **낸 사람은 받는 쪽이 손대기 전까지, 시스템 관리자는 언제나.** 받는 쪽이 접수하거나
    말을 남긴 뒤에 지우면 그쪽이 한 일이 사라진다 — 그때는 반려·완료로 둔다. 관리자가
    지우면 붙어 있던 시험은 남고 연결만 풀린다(`TestRun.commission_item_id` SET NULL).
    """
    if user.is_system_admin:
        return True
    if item.created_by_id != user.id:
        return False
    return item.status in ("draft", "submitted") and not others_spoke


def event_counts(db: Session, commission_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not commission_ids:
        return {}
    return {
        commission_id: int(count)
        for commission_id, count in db.execute(
            select(CommissionEvent.commission_id, func.count())
            .where(CommissionEvent.commission_id.in_(commission_ids))
            .group_by(CommissionEvent.commission_id)
        ).all()
    }


def specimen_names(db: Session, runs: list[TestRun]) -> dict[uuid.UUID, str]:
    ids = {run.specimen_id for run in runs}
    if not ids:
        return {}
    return {
        row.id: row.record_name
        for row in db.execute(
            select(Specimen.id, Specimen.record_name).where(Specimen.id.in_(ids))
        ).all()
    }


def scope_clause(db: Session, user: User, scope: str) -> Any:
    """목록 탭 — `ours`(우리 부서가 낸 것·받은 것) · `mine`(내가 낸 것) ·
    `received`(우리 부서가 받은 것) · `all`(전사).

    **`ours` 가 전에는 「전체」 였다.** 보는 범위가 곧 두 쪽이었으므로 「전체」 가 곧 우리
    부서 것이었다. 보기를 전원에게 연 뒤(ADR 0035 3단계) 「전체」 는 정말 전사가 됐고,
    게시판이 매일 보던 모양을 지키려고 그 자리를 이름을 붙여 남겼다.
    """
    mine = select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
    if scope == "ours":
        return or_(
            Commission.requester_workspace_id.in_(mine),
            Commission.lab_workspace_id.in_(mine),
            Commission.created_by_id == user.id,
        )
    if scope == "mine":
        return Commission.created_by_id == user.id
    if scope == "received":
        return and_(Commission.lab_workspace_id.in_(mine), Commission.status != "draft")
    if scope == "all":
        return None
    raise AppError("MNX-COMMISSIONS-0013", "허용되지 않는 범위입니다.", status=422)
