"""휴지통 — **지운 것을 보고, 되살리고, 영영 지운다.**

## 왜 필요한가

삭제가 소프트라 행은 남는데 **볼 자리가 없었다.** 그래서 지운 것은 "사라진 것"
도 "남은 것" 도 아닌 상태가 됐고, 실제로 사고가 났다(2026-08-28): 이관에서 금속
재료를 지운 뒤 같은 이름으로 다시 넣으려다 전부 막혔는데, 막은 그 행이 **화면
어디에도 없어서** 이유를 알 방법이 없었다.

유니크는 부분 인덱스로 고쳤다(`c3d7b21f9a04`). 그러나 그것은 **막히지 않게** 한
것이지, 지운 것을 **볼 수 있게** 한 것이 아니다. 이 파일이 그 나머지다.

## 되살리기 — 위는 살아 있어야 하고, 아래는 함께 온다

    ↑ 조상   살아 있어야 한다.   아니면 되살려도 화면에서 닿을 수 없다
    ↓ 후손   함께 되살린다.      한 번의 삭제로 함께 죽었으니 함께 살아난다

조상이 죽어 있으면 **막고 무엇을 먼저 되살릴지 말한다.** 조용히 조상까지 되살리지
않는다 — 재료 하나를 되살리려다 시험 200건이 함께 돌아오는 것은 사람이 예상하지
못하는 일이다.

**이름이 이미 남에게 가 있으면 막는다.** 지운 이름을 다시 쓸 수 있게 됐으므로
(그것이 위 수정이다) 되살릴 자리가 이미 차 있을 수 있다. 그때 조용히 덮으면 살아
있는 데이터가 다친다.

## 누가 되살리나 — 지울 수 있는 사람이 (ADR 0035 3단계)

    재료·시료·시편·시험·정의   고칠 수 있는 사람 — 등록자 · 편집을 받은 부서 · 자료 관리자
                               (`permissions.Editor`). 함께 돌아오는 것 **전부**를 그래야 한다
    장비 커넥터                 그 커넥터 부서의 관리자
    안내서                      검토자(자료 관리자)
    영영 지우기                 시스템 관리자만 — 되돌릴 수 없고 디스크를 치운다

전에는 전부 시스템 관리자였다. 등록자가 지울 수는 있는데 되살릴 수는 없었다 — 잘못
누른 사람이 제 손으로 되돌릴 길이 없어서, 사고가 날 때마다 관리자에게 부탁이 갔다.
**함께 돌아오는 것 전부를 본다**: 재료 하나를 되살리면 그 아래 남이 붙인 시험까지
살아난다 — 지우기가 남의 것이 딸린 재료를 막는 것과 같은 규칙이다.

목록도 사람마다 다르다 — **내가 되살릴 수 있는 것만** 보인다(관리자는 전부). 남의
지운 것을 늘어놓으면 누를 수 없는 단추가 목록을 채운다.

## 파일이 정리된 시험 — 막지 않고 알린다 (2026-11-15)

보존기간(기본 30일)이 지나면 저장소 정리(`tests.services.cleanup_storage`)가 지운 시험의
원본 · 곡선 · 처리 결과 파일을 치우고 **행은 남긴다**(`source_path` 를 비운다). 그 시험을
되살리면 곡선 없는 「읽힘」 시험이 돌아온다 — 이름과 계보는 있는데 열면 빈 화면이다.
되살리기를 막지는 않는다(이름 · 계보를 되찾는 것도 쓸모다). 대신 목록 줄 · 되살리기 응답이
「파일이 정리된 시험 N건」 을 말하고(`files_cleaned` · `notice`), 화면은 되살리기 전에 그
말로 한 번 묻는다. 시험은 모두 원본과 함께 만들어지므로(`shared/ingest`) 원본 경로가 빈
시험은 정리된 것이다.

## 영영 지우기 — 되돌릴 수 없다

행을 진짜로 지우고 곡선 파일까지 치운다. **이 길에는 자동이 없다** — 오래된 것을
알아서 비우는 잡을 두지 않는다. 이 저장소에서 되돌릴 수 없는 일은 전부 사람이
한 번 더 누르게 되어 있다.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, event, false, func, select, update
from sqlalchemy.orm import Session

from app.modules.accounts.models import User
from app.modules.commissions.models import Commission
from app.modules.fitting.models import ExportProfile, PropertyCard
from app.modules.grouping.models import GroupResult
from app.modules.guide.models import GuideAsset, GuideDocument, GuideRevision, GuideSection
from app.modules.materials.models import Material, MaterialPart, Sample, Specimen
from app.modules.pipelines.models import PipelineConnector, PipelineInboxItem
from app.modules.processing.models import ProcessingRecipe, ProcessingResult
from app.modules.statistics.models import EnsembleResult
from app.modules.tests.models import Curve, FormatProfile, TestRun, TestSummary, TestType
from app.modules.vocabulary import services as vocabulary_services
from app.shared import audit, dependents, filestore, permissions
from app.shared.errors import AppError, Conflict, Forbidden, NotFound

#: 재료 계층과 시험. **아래로 딸린 것이 있다** — 재료를 되살리면 그 아래 시료·
#: 시편·시험이 함께 돌아온다.
TREE_KINDS = ("material", "sample", "specimen", "test_run")

#: 데이터 수집 체계. **아래로 딸린 것이 없다** — 정의 한 줄이 통째로 하나다.
#:
#: 이 셋은 「이미 저장된 데이터의 뜻」 이라 진짜로 지우면 그 답이 사라진다 —
#: 이 시험의 채널이 무엇을 재는 것이었나, 그 파일을 무엇으로 읽었나. 그래서
#: 지우는 자리를 소프트로 바꾸고 여기로 들여보낸다.
#:
#: 안내서 문서도 여기다(2026-09-05). 소프트 삭제는 됐는데 복구·영구삭제 화면이 없어
#: 지운 안내서가 DB 에 영원히 「지워진 채」 남았다. 절·리비전·그림은 문서에
#: 딸려 있어 되살리면 그대로 돌아오고, 영구 삭제하면 함께 사라진다.
FLAT_KINDS = (
    "test_type",
    "format_profile",
    "recipe",
    "connector",
    "export_profile",
    "guide_document",
)

#: 다루는 것 전부. 계정은 뺐다: 성격이 달라(권한·소속) 같은 표에 섞으면 읽히지
#: 않고, 계정 관리 화면이 이미 따로 있다.
KINDS = TREE_KINDS + FLAT_KINDS

#: 종류 → (모델, 사람이 읽는 이름). 순서는 위에서 아래로 — 화면이 그대로 그린다.
#:
#: **모델 타입을 `Any` 로 둔다.** 넷을 한 규칙으로 다루는 것이 이 파일의 요점인데,
#: 그러면 컬럼 접근이 전부 유니온이 되어 `# type: ignore` 가 줄마다 붙는다. 무시
#: 주석이 스무 개 붙은 코드는 타입을 지키는 것이 아니라 지키는 척하는 것이다.
_MODELS: dict[str, tuple[Any, str]] = {
    "material": (Material, "재료"),
    "sample": (Sample, "시료"),
    "specimen": (Specimen, "시편"),
    "test_run": (TestRun, "시험"),
    "test_type": (TestType, "시험 정의"),
    "format_profile": (FormatProfile, "장비 파일 정의"),
    "recipe": (ProcessingRecipe, "레시피"),
    "connector": (PipelineConnector, "장비 커넥터"),
    "export_profile": (ExportProfile, "해석용 물성 정의"),
    "guide_document": (GuideDocument, "안내서"),
}

#: **자리를 다투는 칸.** 되살릴 때 살아 있는 것이 이미 그 값을 쓰고 있으면 막는다 —
#: DB 의 부분 유니크 인덱스가 보는 것과 같은 칸이어야 한다. 안 맞으면 여기서
#: 통과한 것이 DB 에서 막혀 500 이 된다.
_UNIQUE_COLUMNS = {
    "test_type": ("key",),
    # 정의 셋의 key 는 **전사에서 하나다**(ADR 0035) — 부서 범위가 없다.
    "format_profile": ("key",),
    "recipe": ("key",),
    "connector": ("workspace_id", "hostname"),
    "export_profile": ("key",),
    # 전사 유일. 주소에 쓰는 이름이라 부서 범위가 없다.
    "guide_document": ("key",),
}

#: 이름을 담은 칸. 종류마다 다르다 — 없으면 `record_name` 을 본다.
_NAME_COLUMNS = {
    "test_type": "label",
    "format_profile": "label",
    "recipe": "label",
    "connector": "name",
    "export_profile": "label",
    "guide_document": "title",
}

#: 되살릴 때 되돌려 놓을 기준정보 연결. 지울 때 `release_bindings` 가 뺀 것을
#: 그대로 다시 더한다 — 안 되돌리면 피커의 「쓰는 곳」 이 실제보다 작아진다.
#: **수집 체계 셋은 여기 없다.** 기준정보에 매달리지 않는다 — 없는 키를 읽으면
#: 그대로 KeyError 라, 부르는 쪽이 `.get(kind, ())` 로 받는다.
_BINDINGS = {
    "material": vocabulary_services.MATERIAL_BINDINGS,
    "sample": vocabulary_services.SAMPLE_BINDINGS,
    "specimen": vocabulary_services.SPECIMEN_BINDINGS,
    "test_run": vocabulary_services.TEST_RUN_BINDINGS,
}

#: 적용 부품 줄이 매달린 기준정보 열(파트 · 제품 · 사업부). 재료를 지울 때 `parts.release_all`
#: 이 이 셋의 「쓰는 곳」 을 빼고 줄은 남긴다 — 되살릴 때 여기서 다시 더한다. 전에는 재료의
#: 연결만 되돌려, 지웠다 되살린 재료의 부품 줄 수만큼 수가 작게 남았다(2026-11-15 전반 점검).
_PART_TERMS = ("part_term_id", "product_term_id", "division_term_id")

#: 커밋 뒤에 지울 폴더를 세션에 적어 두는 자리(`remove_files`).
_FILES = "trash_files_to_remove"


def _remove_later(db: Session, folder: str) -> None:
    """그 폴더를 **커밋 뒤에** 지우게 적어 둔다.

    영구 삭제가 파일을 그 자리에서 지우면, 뒤에서 터져 롤백됐을 때 행은 휴지통에 그대로인데
    원본 · 처리 결과 · 마스터커브 파일은 없다 — 되살려도 곡선을 못 여는 시험이 된다(2026-11-15
    전반 점검: 함께 고른 다른 줄이 `MNX-TRASH-0007` 로 막히거나 FK 위반이 나면 그랬다).
    """
    db.info.setdefault(_FILES, []).append(folder)


@event.listens_for(Session, "after_rollback")
def _forget_files(session: Session) -> None:
    """롤백되면 적어 둔 폴더도 잊는다 — 행이 돌아왔는데 파일만 지우면 안 된다."""
    session.info.pop(_FILES, None)


def remove_files(db: Session) -> None:
    """영구 삭제가 적어 둔 폴더를 지운다. **`db.commit()` 뒤에 부른다.**

    파일 실패로 멈추지 않는다 — 이미 사라진 파일이 흔하고(정리 잡이 먼저 치웠을 수 있다), 남은
    파일은 저장소 정리가 다시 잡는다.
    """
    for folder in db.info.pop(_FILES, []):
        with contextlib.suppress(OSError):
            filestore.delete_dir(folder)


@dataclass(frozen=True)
class Item:
    """휴지통의 한 줄."""

    kind: str
    kind_label: str
    id: uuid.UUID
    name: str
    deleted_at: datetime
    workspace_id: uuid.UUID | None
    #: 이 행 아래에 함께 지워진 것. 되살리면 함께 돌아온다.
    below: dict[str, int]
    #: 되살릴 수 있나. 아니면 그 이유.
    blocked: str | None
    #: 함께 돌아올 시험 가운데 **보존기간이 지나 파일이 정리된** 것의 수(머리말).
    files_cleaned: int = 0

    @property
    def notice(self) -> str | None:
        return cleaned_notice(self.files_cleaned)


def cleaned_notice(count: int) -> str | None:
    """「파일이 정리된 시험 N건」 안내. 없으면 `None` — 목록 · 되살리기가 같은 말을 쓴다."""
    if count <= 0:
        return None
    return (
        f"파일이 정리된 시험 {count}건 — 보존기간이 지나 원본 · 곡선 파일을 치웠습니다. "
        "되살리면 곡선 없는 시험으로 돌아옵니다."
    )


def _cleaned(tree: dict[str, list[Any]]) -> int:
    """함께 돌아올 시험 가운데 **원본 경로가 빈** 것 — 저장소 정리가 파일을 치운 시험이다."""
    return sum(1 for run in tree.get("test_run", ()) if not getattr(run, "source_path", None))


def _name(kind: str, row: Any) -> str:
    if kind == "test_run":
        return str(getattr(row, "record_name", "") or getattr(row, "source_filename", ""))
    column = _NAME_COLUMNS.get(kind)
    if column:
        # 정의는 라벨이 사람이 읽는 이름이고, 없으면 key(커넥터는 hostname)가
        # 그것을 대신한다.
        return str(
            getattr(row, column, "")
            or getattr(row, "key", "")
            or getattr(row, "hostname", "")
            or ""
        )
    return str(getattr(row, "record_name", "") or "")


#: 고칠 권한(`permissions.require_edit`)이 붙는 종류 — 되살리는 것도 그 규칙이다.
EDITABLE_KINDS = (*TREE_KINDS, "test_type", "format_profile", "recipe", "export_profile")


def _mine(db: Session, user: User, kind: str) -> Any:
    """**이 사람이 되살릴 수 있는 것**만 남기는 조건. `None` 이면 전부.

    되살리는 규칙(`_require_restore`)과 같은 뜻이어야 한다 — 목록에 떴는데 누르면 막히거나,
    되살릴 수 있는데 목록에 안 뜨면 사람은 둘 중 무엇을 믿을지 모른다. 재료처럼 아래가
    딸린 것은 목록에서는 **그 행**만 보고, 아래에 남의 것이 있으면 `blocked` 가 말한다.
    """
    model = _MODELS[kind][0]
    if kind in EDITABLE_KINDS:
        return permissions.editable_clause(db, user, model)
    if kind == "connector":
        if user.is_system_admin:
            return None
        return model.workspace_id.in_(permissions.managed_workspace_ids(db, user))
    # 안내서 — 검토자만.
    return None if permissions.is_data_steward(user) else false()


def _rows(db: Session, kind: str, *, limit: int, user: User) -> list[Any]:
    model, _ = _MODELS[kind]
    query = select(model).where(model.deleted_at.is_not(None))
    mine = _mine(db, user, kind)
    if mine is not None:
        query = query.where(mine)
    return list(db.scalars(query.order_by(model.deleted_at.desc()).limit(limit)))


# --- 아래에 무엇이 딸려 있나 -------------------------------------------------


def _below(db: Session, kind: str, row: Any) -> dict[str, int]:
    """이 행 아래에 **함께 지워진** 것의 수. 살아 있는 것은 안 센다.

    되살리면 함께 돌아오는 것이 곧 이 숫자다 — 사람이 「복원」 을 누를 근거다.
    """
    if kind == "test_run" or kind in FLAT_KINDS:
        # 정의 한 줄이 통째로 하나다 — 아래로 딸린 것이 없다.
        return {}

    counted: dict[str, int] = {}
    # **함께 지워진 것만 센다** — 되살리기가 손대는 나무(`_tree(together=True)`)와 같은 수.
    at = row.deleted_at
    if kind == "material":
        samples = _ids(db, Sample, Sample.material_id == row.id, at)
        specimens = _ids(db, Specimen, Specimen.sample_id.in_(samples), at) if samples else []
    else:  # sample
        samples = []
        specimens = _ids(db, Specimen, Specimen.sample_id == row.id, at)

    if kind == "specimen":
        specimens = [row.id]

    if samples:
        counted["시료"] = len(samples)
    if specimens and kind != "specimen":
        counted["시편"] = len(specimens)
    if specimens:
        runs = db.scalar(
            select(func.count())
            .select_from(TestRun)
            .where(TestRun.specimen_id.in_(specimens), TestRun.deleted_at == at)
        )
        if runs:
            counted["시험"] = int(runs)
    return counted


def _ids(db: Session, model: Any, where: Any, at: datetime) -> list[uuid.UUID]:
    """**함께 지워진** 자식의 id — 살아 있는 자식도, 따로 먼저 지운 자식도 되살릴
    대상이 아니다."""
    return list(db.scalars(select(model.id).where(where, model.deleted_at == at)))


# --- 되살릴 수 있나 ----------------------------------------------------------


def _blocker(db: Session, kind: str, row: Any) -> str | None:
    """되살리기를 막는 이유. 없으면 `None`.

    **막는 것이 둘이다** — 조상이 죽어 있거나, 자리가 이미 차 있거나.
    """
    if kind in FLAT_KINDS:
        # **그 key 를 살아 있는 것이 이미 쓰고 있으면 못 되살린다.** 부분 유니크
        # 인덱스라 DB 도 막는데, 여기서 먼저 잡아 **사람이 읽을 말**로 알린다 —
        # 안 그러면 500 이 나고 화면은 "서버 오류" 만 적는다.
        model = _MODELS[kind][0]
        scope = [model.deleted_at.is_(None)]
        for name in _UNIQUE_COLUMNS[kind]:
            column = getattr(model, name)
            mine = getattr(row, name)
            # **`== None` 으로 쓰면 안 된다.** 전역 정의는 소유 부서가 NULL 인데
            # SQL 에서 `NULL = NULL` 은 참이 아니라 NULL 이라 **아무것도 안
            # 걸린다** — 막아야 할 자리에서 조용히 통과한다. 유니크 인덱스가
            # `nulls_not_distinct` 를 쓰는 것과 같은 이유다.
            scope.append(column.is_(None) if mine is None else column == mine)
        taken = db.scalar(select(func.count()).select_from(model).where(*scope))
        if taken:
            what = _name(kind, row) or "그것"
            return (
                f"같은 자리를 쓰는 {_MODELS[kind][1]} 가 이미 있습니다 ({what}). "
                f"그것을 먼저 지우거나 이름을 바꾸세요."
            )
        return None

    if kind == "material":
        taken = db.scalar(
            select(func.count())
            .select_from(Material)
            .where(
                Material.record_name == row.record_name,
                Material.owner_workspace_id == row.owner_workspace_id,
                Material.deleted_at.is_(None),
            )
        )
        if taken:
            return (
                f"같은 이름의 재료가 이미 살아 있습니다: {row.record_name}. "
                f"그쪽을 지우거나 이름을 바꾼 뒤에 되살리세요."
            )
        return None

    if kind == "sample":
        material = db.get(Material, row.material_id)
        if material is None or material.deleted_at is not None:
            return "상위 재료가 지워져 있습니다. 재료를 먼저 되살리세요."
        return _seq_taken(db, Sample, Sample.material_id == row.material_id, row, "시료")

    if kind == "specimen":
        sample = db.get(Sample, row.sample_id)
        if sample is None or sample.deleted_at is not None:
            return "상위 시료가 지워져 있습니다. 시료를 먼저 되살리세요."
        return _seq_taken(
            db,
            Specimen,
            (Specimen.sample_id == row.sample_id) & (Specimen.orientation == row.orientation),
            row,
            "시편",
        )

    specimen = db.get(Specimen, row.specimen_id)
    if specimen is None or specimen.deleted_at is not None:
        return "상위 시편이 지워져 있습니다. 시편을 먼저 되살리세요."
    return None


def _seq_taken(db: Session, model: Any, where: Any, row: Any, label: str) -> str | None:
    taken = db.scalar(
        select(func.count())
        .select_from(model)
        .where(where, model.seq_no == row.seq_no, model.deleted_at.is_(None))
    )
    if taken:
        return f"그 자리에 살아 있는 {label} 가 이미 있습니다 ({row.seq_no}번)."
    return None


# --- 목록 -------------------------------------------------------------------


def listing(db: Session, *, kind: str | None, limit: int, user: User) -> list[Item]:
    """지운 것 목록. **최근에 지운 것부터.** 이 사람이 되살릴 수 있는 것만(`_mine`).

    `kind` 를 주면 그 종류만. 안 주면 넷을 모아 한 표로 낸다 — 사람은 "무엇을
    지웠더라" 를 종류로 기억하지 않는다.
    """
    kinds = [kind] if kind else list(KINDS)
    items: list[Item] = []
    editor = permissions.editor(db, user)
    for one in kinds:
        if one not in _MODELS:
            raise AppError("MNX-TRASH-0001", f"모르는 종류입니다: {one}", status=422)
        for row in _rows(db, one, limit=limit, user=user):
            # 함께 돌아올 나무는 한 번만 짓는다 — 남의 자료 판정과 「파일이 정리된 시험」 이
            # 같이 쓴다.
            tree = _tree(db, one, row, together=True) if one in TREE_KINDS else None
            items.append(
                Item(
                    kind=one,
                    kind_label=_MODELS[one][1],
                    id=row.id,
                    name=_name(one, row),
                    deleted_at=row.deleted_at,
                    workspace_id=getattr(row, "workspace_id", None)
                    or getattr(row, "owner_workspace_id", None),
                    below=_below(db, one, row),
                    blocked=_blocker(db, one, row)
                    or _foreign(db, editor, one, row, tree=tree),
                    files_cleaned=_cleaned(tree) if tree is not None else 0,
                )
            )
    items.sort(key=lambda item: item.deleted_at, reverse=True)
    return items[:limit]


# --- 누가 되살리나 ------------------------------------------------------------


def _foreign(
    db: Session,
    editor: permissions.Editor,
    kind: str,
    row: Any,
    *,
    tree: dict[str, list[Any]] | None = None,
) -> str | None:
    """함께 돌아올 것 중 **이 사람이 못 고치는 것** — 있으면 그 까닭.

    지우기가 남의 것이 딸린 재료를 막는 것(`materials.services.foreign_descendants`)과
    같은 규칙이다. 되살리기가 더 넓으면, 지울 수 없던 남의 시험을 되살리기로 건드리게
    된다. `tree` 를 주면 그 나무(`_tree(together=True)`)를 쓴다 — 목록이 한 번만 짓는다.
    """
    if kind not in TREE_KINDS:
        return None
    if tree is None:
        tree = _tree(db, kind, row, together=True)
    counts: dict[tuple[str, uuid.UUID | None], int] = {}
    for one in TREE_KINDS:
        for target in tree[one]:
            if target.id == row.id or editor.allows(target):
                continue
            key = (_MODELS[one][1], permissions.owner_of(target)[0])
            counts[key] = counts.get(key, 0) + 1
    if not counts:
        return None
    ids = {user_id for _, user_id in counts if user_id is not None}
    names = (
        {
            found.id: found.display_name
            for found in db.scalars(select(User).where(User.id.in_(ids)))
        }
        if ids
        else {}
    )
    said = ", ".join(
        f"{label} {count}건({names.get(user_id, '등록자 없음') if user_id else '등록자 없음'})"
        for (label, user_id), count in counts.items()
    )
    return (
        f"함께 돌아올 것 중 남의 자료가 있습니다: {said}. "
        "그 사람이나 자료 관리자가 되살립니다."
    )


def _require_restore(db: Session, user: User, kind: str, row: Any) -> None:
    """되살릴 수 있는가 — **지울 수 있는 사람이 되살린다**(ADR 0035 3단계).

    전에는 시스템 관리자만이었다. 등록자가 지울 수는 있는데 되살릴 수는 없어서, 잘못
    누른 사람이 제 손으로 되돌릴 길이 없었다.
    """
    if kind in EDITABLE_KINDS:
        permissions.require_edit(db, user, row, code="MNX-TRASH-0006")
        foreign = _foreign(db, permissions.editor(db, user), kind, row)
        if foreign:
            raise Forbidden("MNX-TRASH-0006", foreign)
        return
    if kind == "connector":
        if user.is_system_admin or row.workspace_id in permissions.managed_workspace_ids(
            db, user
        ):
            return
        raise Forbidden(
            "MNX-TRASH-0006", "장비 커넥터는 그 커넥터 부서의 관리자가 되살립니다."
        )
    if permissions.is_data_steward(user):
        return
    raise Forbidden("MNX-TRASH-0006", "안내서는 검토자(자료 관리자)가 되살립니다.")


def _get(db: Session, kind: str, item_id: uuid.UUID) -> Any:
    if kind not in _MODELS:
        raise AppError("MNX-TRASH-0001", f"모르는 종류입니다: {kind}", status=422)
    model, label = _MODELS[kind]
    row = db.get(model, item_id)
    if row is None:
        raise NotFound("MNX-TRASH-0002", f"그 {label} 를 찾을 수 없습니다.")
    if row.deleted_at is None:
        raise Conflict("MNX-TRASH-0003", f"이 {label} 는 지워져 있지 않습니다.")
    return row


# --- 되살리기 ----------------------------------------------------------------


def _tree(db: Session, kind: str, row: Any, *, together: bool = False) -> dict[str, list[Any]]:
    """이 행과 그 아래 지워진 것.

    `together` 면 **이 행과 함께 지워진 것만**(같은 `deleted_at`) — 되살리기 · 그 숫자 · 남의
    자료 판정이 쓴다. 통째로 지우는 길은 모두 한 시각(`now`)을 찍는다. 전에는 「그 아래
    지워진 것 전부」 였다 — 실패한 시험만 먼저 치운 시편을 나중에 시료째 지웠다 되살리면
    치웠던 실패 시험까지 돌아왔고, 남이 먼저 지운 자기 시편이 끼어 되살리기가 막혔다
    (2026-10-20 검토, 골라 지우기가 이 일을 흔하게 만들었다).

    영구 삭제는 `together=False` — **아래 지워진 것 전부**를 가져간다. 부모 행이 사라지는데
    먼저 지운 자식만 남으면 FK 가 막는다.
    """
    if kind in FLAT_KINDS:
        # 아래가 없다. 자기 하나뿐인 나무다.
        return {one: ([row] if one == kind else []) for one in KINDS}

    at = row.deleted_at if together else None
    materials: list[Any] = [row] if kind == "material" else []
    samples: list[Any] = [row] if kind == "sample" else []
    specimens: list[Any] = [row] if kind == "specimen" else []
    runs: list[Any] = [row] if kind == "test_run" else []

    if kind == "material":
        samples = _dead(db, Sample, Sample.material_id == row.id, at)
    if kind in ("material", "sample"):
        parents = [s.id for s in samples] or ([row.id] if kind == "sample" else [])
        specimens = _dead(db, Specimen, Specimen.sample_id.in_(parents), at) if parents else []
    if kind in ("material", "sample", "specimen"):
        parents = [s.id for s in specimens] or ([row.id] if kind == "specimen" else [])
        runs = _dead(db, TestRun, TestRun.specimen_id.in_(parents), at) if parents else []

    return {
        "material": materials,
        "sample": samples,
        "specimen": specimens,
        "test_run": runs,
        **{one: [] for one in FLAT_KINDS},
    }


def _dead(db: Session, model: Any, where: Any, at: datetime | None = None) -> list[Any]:
    """지워진 자식. `at` 이 있으면 **그 시각에 함께 지워진 것만.**"""
    query = select(model).where(where, model.deleted_at.is_not(None))
    if at is not None:
        query = query.where(model.deleted_at == at)
    return list(db.scalars(query))


@dataclass(frozen=True)
class Done:
    """무엇에 손댔는지. 화면이 그대로 말한다."""

    name: str
    counts: dict[str, int]
    #: 되살린 시험 가운데 파일이 정리돼 곡선 없이 돌아온 것(머리말). 영구 삭제는 0.
    files_cleaned: int = 0

    @property
    def said(self) -> str:
        parts = [f"{label} {count}건" for label, count in self.counts.items() if count]
        return ", ".join(parts) if parts else "없음"

    @property
    def notice(self) -> str | None:
        return cleaned_notice(self.files_cleaned)


def restore(db: Session, kind: str, item_id: uuid.UUID, *, actor: User) -> Done:
    """되살린다 — **이 행과 그 아래 함께 지워진 것 전부.**

    **커밋은 부르는 쪽이 한다**(`delete_tree` 와 같은 규칙).
    """
    row = _get(db, kind, item_id)
    _require_restore(db, actor, kind, row)
    blocked = _blocker(db, kind, row)
    if blocked:
        raise Conflict("MNX-TRASH-0004", blocked)

    tree = _tree(db, kind, row, together=True)
    counts: dict[str, int] = {}
    for one in KINDS:
        rows = tree[one]
        if not rows:
            continue
        counts[_MODELS[one][1]] = len(rows)
        for target in rows:
            target.deleted_at = None
            # 지울 때 뺀 것을 그대로 되돌린다. **수집 체계 셋은 매달린 것이 없다.**
            for binding in _BINDINGS.get(one, ()):
                vocabulary_services.bump_usage(db, getattr(target, binding.column), 1)
            if one == "material":
                for part in db.scalars(
                    select(MaterialPart).where(MaterialPart.material_id == target.id)
                ):
                    for column in _PART_TERMS:
                        vocabulary_services.bump_usage(db, getattr(part, column), 1)

    # 막지 않고 알린다 — 곡선 없는 시험으로 돌아온다는 것을 응답이 말한다(머리말).
    done = Done(name=_name(kind, row), counts=counts, files_cleaned=_cleaned(tree))
    audit.record(
        db,
        action=audit.TRASH_RESTORED,
        actor=actor,
        target_table=_MODELS[kind][0].__tablename__,
        target_id=item_id,
        target_label=done.name,
        workspace_id=getattr(row, "workspace_id", None)
        or getattr(row, "owner_workspace_id", None),
        changes={"deleted_at": {"before": "set", "after": None}, "restored": done.counts},
    )
    return done


# --- 영영 지우기 -------------------------------------------------------------


def purge(db: Session, kind: str, item_id: uuid.UUID, *, actor: User) -> Done:
    """행을 진짜로 지운다. **되돌릴 수 없다.**

    곡선 파일까지 치운다 — 행만 지우면 디스크에 주인 없는 파일이 남고, 그것은
    아무도 찾지 못하는 용량이 된다.

    **감사 기록을 먼저 남긴다.** 행이 사라지고 나면 무엇이었는지 적을 수 없다.
    """
    return _purge_row(db, kind, _get(db, kind, item_id), actor=actor)[0]


def _purge_row(
    db: Session, kind: str, row: Any, *, actor: User
) -> tuple[Done, dict[str, list[Any]]]:
    """`purge` 의 알맹이. **지운 나무를 함께 돌려준다** — 여럿을 한꺼번에 지울 때
    「이미 이 나무에 딸려 사라진 것」 을 알아야 같은 행을 두 번 지우지 않는다."""
    item_id = row.id
    if kind == "test_type":
        _release_test_type(db, row)
    tree = _tree(db, kind, row)
    # **측정 의뢰가 가리키는 시료는 못 지운다**(2026-10-04). `commissions.sample_id` 는
    # RESTRICT 라 지우는 순간 500 이었다. 의뢰는 부서 사이의 기록이라 시료가 사라져도
    # 남아야 한다 — 그래서 시료 쪽을 막고 어느 의뢰인지 말한다.
    held = (
        [
            seq
            for seq in db.scalars(
                select(Commission.seq).where(
                    Commission.sample_id.in_([one.id for one in tree["sample"]])
                )
            )
        ]
        if tree["sample"]
        else []
    )
    if held:
        raise Conflict(
            "MNX-TRASH-0007",
            "측정 의뢰가 이 시료를 가리키고 있어 영구 삭제할 수 없습니다 — 의뢰 "
            + ", ".join(f"#{seq}" for seq in sorted(held))
            + ". 의뢰는 기록으로 남아야 해서 시료를 지우지 않습니다.",
        )
    counts = {_MODELS[one][1]: len(tree[one]) for one in KINDS if tree[one]}
    # **재료에서 나온 것들도 함께 간다.** 카드·대표 곡선·글로벌 피팅 결과는 재료를
    # FK 로 가리키는데 나무(재료-시료-시편-시험)에는 없어서, 재료를 지우는 순간 FK 가
    # 막고 500 이 났다(2026-09-05 순환 점검 — 카드를 만든 재료만 그랬다). 재료가
    # 영영 사라지는데 그 재료의 카드만 남을 이유가 없다. 몇 장인지는 적는다.
    derived = _derived_of_materials(db, [one.id for one in tree["material"]])
    counts.update({label: len(rows) for label, (_, rows) in derived.items() if rows})
    done = Done(name=_name(kind, row), counts=counts)

    audit.record(
        db,
        action=audit.TRASH_PURGED,
        actor=actor,
        target_table=_MODELS[kind][0].__tablename__,
        target_id=item_id,
        target_label=done.name,
        workspace_id=getattr(row, "workspace_id", None)
        or getattr(row, "owner_workspace_id", None),
        changes={"purged": done.counts},
    )

    # **아래에서 위로.** 위부터 지우면 FK 가 막고, 막힌 자리에서 이미 지운 것은
    # 돌아오지 않는다.
    if kind in FLAT_KINDS:
        # **결과가 가리키던 연결을 먼저 끊는다.** 지울 때는 소프트라 FK 가 살아
        # 있었는데, 진짜로 지우면 그 참조가 깨진다 — 500 이 아니라 여기서 푼다.
        if kind == "recipe":
            db.execute(
                update(ProcessingResult)
                .where(ProcessingResult.recipe_id == row.id)
                .values(recipe_id=None)
            )
        if kind == "connector":
            # **수집함 항목도 함께 간다**(2026-10-04). 커넥터를 지워도(소프트) 수집함은
            # 남기지만, 영구 삭제는 `connector_id` 가 커넥터를 가리켜 500 이었다.
            for inbox in list(
                db.scalars(
                    select(PipelineInboxItem).where(PipelineInboxItem.connector_id == row.id)
                )
            ):
                if inbox.source_path:
                    _remove_later(db, str(inbox.source_path).rsplit("/", 1)[0])
                db.delete(inbox)
            db.flush()
        if kind == "guide_document":
            # 절 → 리비전 → 그림. FK 에 ondelete 가 없으니 아래부터 손으로.
            sections = list(
                db.scalars(select(GuideSection.id).where(GuideSection.document_id == row.id))
            )
            if sections:
                db.execute(delete(GuideRevision).where(GuideRevision.section_id.in_(sections)))
                db.execute(delete(GuideSection).where(GuideSection.id.in_(sections)))
            for asset in list(
                db.scalars(select(GuideAsset).where(GuideAsset.document_id == row.id))
            ):
                _remove_later(db, str(asset.path).rsplit("/", 1)[0])
                db.delete(asset)
            db.flush()
        db.delete(row)
        return done, tree

    runs: Sequence[Any] = tree["test_run"]
    for run in runs:
        _purge_run(db, run)
    db.flush()
    # 카드 → 대표 곡선 → 글로벌 피팅 결과. 카드가 대표 곡선을 가리키므로 카드가 먼저다.
    for _label, (_model, rows) in derived.items():
        for target in rows:
            db.delete(target)
        db.flush()
    # **적용 부품 줄을 먼저 지운다**(2026-11-15 전반 점검). `material_parts.material_id` 에는
    # ondelete 가 없고 소프트 삭제는 줄을 남긴다 — 부품이 달린 재료의 영구 삭제는 언제나 FK
    # 위반으로 500 이었다. 「쓰는 곳」 수는 지울 때 이미 뺐다.
    if tree["material"]:
        db.execute(
            delete(MaterialPart).where(
                MaterialPart.material_id.in_([one.id for one in tree["material"]])
            )
        )
    for one in ("specimen", "sample", "material"):
        for target in tree[one]:
            db.delete(target)
        # **한 층을 지우고 밀어낸다.** `db.delete` 는 표시만 하고 실제 순서는
        # flush 가 정하는데, 시료-재료 사이에 ORM 관계가 없어 SQLAlchemy 는
        # 둘의 의존을 모른다 — 표시만 해 두면 재료를 먼저 지우려다 FK 가 막고
        # 500 이 난다. 실측(2026-08-31): 재료를 통째로 영구삭제하면 언제나 터졌다.
        # 한 줄짜리 삭제도 같은 길이라 같이 고쳤다 — 시편만 지우는 시험뿐이라
        # 안 걸렸다.
        db.flush()
    return done, tree


def _derived_of_materials(
    db: Session, material_ids: Sequence[uuid.UUID]
) -> dict[str, tuple[type[Any], list[Any]]]:
    """재료에서 나온 행들 — 지우는 차례대로. 비면 빈 목록."""
    if not material_ids:
        return {}
    found: dict[str, tuple[type[Any], list[Any]]] = {}
    for label, model in (
        ("물성 카드", PropertyCard),
        ("대표 곡선", EnsembleResult),
        ("글로벌 피팅 결과", GroupResult),
    ):
        rows = list(db.scalars(select(model).where(model.material_id.in_(material_ids))))
        found[label] = (model, rows)
    return found


@dataclass(frozen=True)
class PurgedMany:
    """여러 줄을 한꺼번에 영영 지운 결과."""

    requested: int
    purged: int
    """실제로 지운 줄. 겹쳐서 건너뛴 것은 안 센다."""
    skipped: int
    """**앞서 지운 것에 딸려 이미 사라진** 줄. 사고가 아니라 정상이다."""
    counts: dict[str, int]

    @property
    def said(self) -> str:
        parts = [f"{label} {count}건" for label, count in self.counts.items() if count]
        return ", ".join(parts) if parts else "없음"


#: 여럿을 영구 삭제하는 순서 — 계층 위부터, 다만 **시험 정의는 맨 뒤**(2026-12-22, 기능 점검
#: D1). 형식 · 레시피가 정의를 가리켜서, 함께 골랐을 때 정의를 먼저 지우면 아직 남은 형식에
#: 막혔다(그때는 FK 로 500).
_PURGE_ORDER = (*(one for one in KINDS if one != "test_type"), "test_type")


def _release_test_type(db: Session, row: TestType) -> None:
    """시험 정의를 영구 삭제하기 전 — 끊을 것은 끊고, 남은 것은 **무엇이 몇 개인지 말하고**
    막는다.

    기능 점검 D1(2026-12-22): 지울 때(소프트)는 시험 수만 보고 영구 삭제는 아무것도 안 봐서,
    형식 · 레시피 · 카드 · 대표 곡선 · 의뢰 항목이 정의를 가리키면 FK 로 500 이었다. 무엇이
    가리키는지는 의존성 레지스트리가 센다 — 손으로 적은 목록은 새 표를 못 따라간다.

    - **수집함 항목은 끊는다** — 감지한 종류일 뿐이라(nullable) 붙일 때 종류를 다시 고른다.
    - **나머지는 막는다** — 형식 · 레시피는 사람이 만든 정의라 말없이 사라지면 안 되고, 카드 ·
      대표 곡선은 고치지 않는 기록이며, 의뢰 항목은 부서 사이의 기록이다(RESTRICT). 휴지통에
      있는 형식 · 레시피는 함께 골라 지우면 된다 — `purge_many` 가 정의를 맨 뒤에 지운다.

    **세기 전에 밀어낸다** — 세션이 `autoflush=False` 라 앞서 지운 형식이 아직 남아 보인다.
    """
    db.flush()
    db.execute(
        update(PipelineInboxItem)
        .where(PipelineInboxItem.test_type_id == row.id)
        .values(test_type_id=None)
    )
    stuck = dependents.blocking(dependents.references_to(db, table="test_types", pk=row.id))
    if stuck:
        raise Conflict(
            "MNX-TRASH-0008",
            f"이 시험 정의를 가리키는 것이 있어 영구 삭제할 수 없습니다 — "
            f"{dependents.describe(stuck)}. 그것을 먼저 지우세요. 휴지통에 있는 형식 · "
            f"레시피는 함께 골라 영구 삭제하면 됩니다.",
        )


def purge_many(
    db: Session, targets: Sequence[tuple[str, uuid.UUID]], *, actor: User
) -> PurgedMany:
    """고른 줄을 한꺼번에 영영 지운다. **되돌릴 수 없다.**

    ## 겹쳐 고른 것을 서버가 푼다

    재료와 그 아래 시료를 함께 골랐다면, 재료를 지우는 순간 시료도 사라진다.
    화면이 하나씩 부르면 두 번째 요청이 「없는 행」 으로 터지고, **앞엣것은 이미
    지워졌으므로 되돌릴 수도 없다.** 그래서 여기서 계층 위부터 지우고, 앞선
    나무에 딸려 사라진 것은 건너뛴다 — 건너뛴 수는 세어서 화면에 말한다.

    ## 한 트랜잭션이다

    중간에 하나가 터지면 전부 되돌아간다(커밋은 부르는 쪽이 한다). 열 개를
    골랐는데 셋만 지워진 채 오류를 보는 것보다, 아무것도 안 지워진 편이 낫다 —
    **무엇이 남았는지 다시 세어야 하는 상태**를 만들지 않는다.
    """
    # **계층 위부터.** 부모를 먼저 지우면 함께 고른 아래는 자연히 사라진다.
    # 아래부터 지우면 부모를 지울 때 이미 없는 행을 또 지우려 든다.
    order = {kind: n for n, kind in enumerate(_PURGE_ORDER)}
    ordered = sorted(dict.fromkeys(targets), key=lambda one: order.get(one[0], len(order)))

    gone: set[tuple[str, uuid.UUID]] = set()
    counts: dict[str, int] = {}
    purged = 0
    for kind, item_id in ordered:
        if (kind, item_id) in gone:
            continue
        done, tree = _purge_row(db, kind, _get(db, kind, item_id), actor=actor)
        for one in KINDS:
            gone.update((one, target.id) for target in tree[one])
        for label, count in done.counts.items():
            counts[label] = counts.get(label, 0) + count
        purged += 1

    requested = len(dict.fromkeys(targets))
    return PurgedMany(
        requested=requested,
        purged=purged,
        skipped=requested - purged,
        counts=counts,
    )


def _purge_run(db: Session, run: Any) -> None:
    """시험 하나와 그 곡선·요약값·처리 결과·파일.

    **처리 결과도 함께 지운다.** `processing_results.test_run_id` 에는 ondelete 가
    없어서, 결과를 한 번이라도 저장한 시험을 영구 삭제하면 FK 위반으로 500 이었고
    `purge_many` 는 한 트랜잭션이라 함께 고른 것까지 전부 안 지워졌다(2026-09-05
    점검). 결과는 그 시험의 파생물이라 남길 이유가 없다 — 채택 요약도 같이 간다.
    마스터커브 행은 CASCADE 로 사라지지만 **파일은 남았다** — 곁 폴더도 지운다.
    """
    db.execute(delete(Curve).where(Curve.test_run_id == run.id))
    db.execute(delete(TestSummary).where(TestSummary.test_run_id == run.id))
    # 커넥터로 들어온 시험이면 수집함 항목이 이 시험을 가리킨다(ondelete 없음) — 끊지 않으면
    # 500 이었다(2026-10-04). 항목은 「버림」 으로 남긴다: 그 파일이 들어왔었다는 기록이다.
    db.execute(
        update(PipelineInboxItem)
        .where(PipelineInboxItem.test_run_id == run.id)
        .values(test_run_id=None, status="discarded")
    )
    db.execute(delete(ProcessingResult).where(ProcessingResult.test_run_id == run.id))
    # **파일은 커밋 뒤에 지운다**(`_remove_later`) — 여기서 지우면 롤백돼도 파일은 안 돌아온다.
    source = getattr(run, "source_path", None)
    if source:
        _remove_later(db, str(source).rsplit("/", 1)[0])
    # 원본을 바꾼 시험은 판마다 `source/v2/…` 에 둔다 — 위는 지금 판의 폴더만 지운다.
    _remove_later(db, f"{filestore.run_dir(run.id, run.created_at)}/source")
    for kind in filestore.SIDE_DIRS:
        _remove_later(db, filestore.side_dir(kind, run.id))
    db.delete(run)
