"""휴지통 — **지운 것이 보이고, 되살아나고, 영영 사라진다.**

이 화면이 없어서 실제로 막혔다(2026-08-28). 이관에서 금속 재료를 지운 뒤 같은
이름으로 다시 넣으려다 전부 실패했는데, 막고 있던 그 행이 **화면 어디에도 없어서**
이유를 알 방법이 없었다.

**되돌릴 수 없는 자리라 사보타주 등급이 높다**(AGENTS: 삭제·병합). 그래서 무는
자리를 고를 때 「목록에 뜬다」 보다 **「잘못 되살리지 않는다」·「엉뚱한 것을 안
지운다」** 를 우선한다.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.trash import services
from app.shared.errors import AppError

SECC: dict[str, Any] = {
    "family": "Metal",
    "category": "Steel",
    "grade": "SECC",
    "details": "MDOI",
    "spec_thickness": 1.0,
}


def _tree(
    client: TestClient, headers: dict[str, str], details: str = "MDOI"
) -> dict[str, Any]:
    """재료 → 시료 → 시편 한 벌. **한 시험에서 둘을 만들 때는 `details` 를 가른다** —
    이름이 `등급_details_두께` 라 그대로 두면 두 번째가 409 로 막힌다."""
    material = client.post(
        "/api/materials", json={**SECC, "details": details}, headers=headers
    )
    assert material.status_code == 201, material.text
    material_id = material.json()["id"]
    sample = client.post(
        f"/api/materials/{material_id}/samples", json={}, headers=headers
    ).json()
    specimen = client.post(
        f"/api/samples/{sample['id']}/specimens",
        json={"orientation": "MD", "seq_no": 1},
        headers=headers,
    ).json()
    return {"material": material.json(), "sample": sample, "specimen": specimen}


def _trash(client: TestClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    response = client.get("/api/trash", headers=headers)
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()
    return rows


class Test지운_것이_보인다:
    def test_지우면_목록에_뜬다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**이게 없어서 사고가 났다.** 목록에서 사라진 행이 이름을 붙들고 있는데
        그 행을 볼 데가 없으면, 사람은 「이미 있습니다」 를 설명할 수 없다."""
        made = _tree(client, admin_headers)
        client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        rows = _trash(client, admin_headers)
        mine = [row for row in rows if row["id"] == made["specimen"]["id"]]
        assert mine, "지운 시편이 휴지통에 안 보인다"
        assert mine[0]["kind"] == "specimen"
        assert mine[0]["kind_label"] == "시편"

    def test_안_지운_것은_안_뜬다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """살아 있는 것이 섞이면 이 목록은 그냥 전체 목록이 된다."""
        made = _tree(client, admin_headers)
        rows = _trash(client, admin_headers)
        assert not [row for row in rows if row["id"] == made["material"]["id"]]

    def test_아래에_무엇이_딸렸는지_함께_말한다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**되살리기를 누를 근거다.** 화면이 스스로 세면 사람이 본 숫자와
        실제로 돌아오는 것이 어긋난다."""
        made = _tree(client, admin_headers)
        gone = client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )
        assert gone.status_code == 200, gone.text

        rows = _trash(client, admin_headers)
        material = next(row for row in rows if row["id"] == made["material"]["id"])
        assert material["below"].get("시료") == 1
        assert material["below"].get("시편") == 1

    def test_시스템_관리자만_본다(self, client: TestClient) -> None:
        """지운 것 목록은 **무엇이 있었는지**를 그대로 드러낸다."""
        assert client.get("/api/trash").status_code == 401


class Test되살린다:
    def test_되살리면_다시_보인다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        made = _tree(client, admin_headers)
        client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        back = client.post(
            f"/api/trash/specimen/{made['specimen']['id']}/restore", headers=admin_headers
        )
        assert back.status_code == 200, back.text

        alive = client.get(
            f"/api/samples/{made['sample']['id']}/specimens", headers=admin_headers
        ).json()
        assert [one for one in alive if one["id"] == made["specimen"]["id"]]
        assert not [
            row for row in _trash(client, admin_headers) if row["id"] == made["specimen"]["id"]
        ]

    def test_아래까지_함께_돌아온다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """한 번의 삭제로 함께 죽었으니 함께 살아나야 한다. 재료만 살아나면
        **화면에서 닿을 수 없는 시료·시편**이 남는다."""
        made = _tree(client, admin_headers)
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )

        back = client.post(
            f"/api/trash/material/{made['material']['id']}/restore", headers=admin_headers
        )
        assert back.status_code == 200, back.text
        assert back.json()["counts"].get("시편") == 1

        alive = client.get(
            f"/api/samples/{made['sample']['id']}/specimens", headers=admin_headers
        ).json()
        assert [one for one in alive if one["id"] == made["specimen"]["id"]]

    def test_따로_먼저_지운_것은_함께_돌아오지_않는다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**함께 지운 것만** 돌아온다(2026-10-20 검토). 잘못 올린 시편을 먼저 치우고 나중에
        재료를 통째로 지웠다 되살리면, 치웠던 시편까지 살아났다 — 「그 아래 지워진 것 전부」 를
        봤기 때문이다. 영영 지울 때는 아래 전부를 가져가야 한다(남으면 FK 가 막는다)."""
        made = _tree(client, admin_headers)
        early = client.post(
            f"/api/samples/{made['sample']['id']}/specimens",
            json={"orientation": "TD", "seq_no": 2},
            headers=admin_headers,
        ).json()
        assert client.delete(
            f"/api/specimens/{early['id']}", headers=admin_headers
        ).status_code in (
            200,
            204,
        )
        gone = client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )
        assert gone.status_code == 200, gone.text
        material = next(
            row for row in _trash(client, admin_headers) if row["id"] == made["material"]["id"]
        )
        assert material["below"].get("시편") == 1

        back = client.post(
            f"/api/trash/material/{made['material']['id']}/restore", headers=admin_headers
        )
        assert back.status_code == 200, back.text
        assert back.json()["counts"].get("시편") == 1
        alive = {
            one["id"]
            for one in client.get(
                f"/api/samples/{made['sample']['id']}/specimens", headers=admin_headers
            ).json()
        }
        assert made["specimen"]["id"] in alive and early["id"] not in alive
        assert [row for row in _trash(client, admin_headers) if row["id"] == early["id"]]

        # 다시 통째로 지우고 영영 지우면 — 먼저 지운 시편까지 가져간다.
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )
        purged = client.delete(
            f"/api/trash/material/{made['material']['id']}?confirm=true", headers=admin_headers
        )
        assert purged.status_code == 200, purged.text
        assert not [row for row in _trash(client, admin_headers) if row["id"] == early["id"]]

    def test_이름이_이미_차_있으면_막는다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**지운 이름을 다시 쓸 수 있게 한 것과 짝이다**(v1.126.0). 그 이름으로
        새 재료가 이미 만들어졌을 수 있고, 그때 조용히 되살리면 살아 있는 쪽이
        다친다 — 유니크가 터지거나 둘 중 하나가 안 보이게 된다."""
        first = client.post("/api/materials", json=SECC, headers=admin_headers).json()
        assert (
            client.delete(f"/api/materials/{first['id']}", headers=admin_headers).status_code
            == 204
        )
        again = client.post("/api/materials", json=SECC, headers=admin_headers)
        assert again.status_code == 201, again.text

        row = next(row for row in _trash(client, admin_headers) if row["id"] == first["id"])
        assert row["blocked"], "막아야 하는데 안 막았다"
        assert "이미 살아 있습니다" in row["blocked"]

        blocked = client.post(
            f"/api/trash/material/{first['id']}/restore", headers=admin_headers
        )
        assert blocked.status_code == 409, blocked.text

    def test_상위가_죽어_있으면_막고_무엇부터인지_말한다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**「안 됨」 만으로는 못 빠져나간다.** 무엇을 먼저 되살려야 하는지까지
        말해야 한다 — 처리 화면에서 「그냥 비활성」 으로 같은 실패를 했다."""
        made = _tree(client, admin_headers)
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )

        row = next(
            row for row in _trash(client, admin_headers) if row["id"] == made["specimen"]["id"]
        )
        assert row["blocked"] and "시료를 먼저" in row["blocked"]

    def test_안_지운_것은_못_되살린다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        made = _tree(client, admin_headers)
        response = client.post(
            f"/api/trash/material/{made['material']['id']}/restore", headers=admin_headers
        )
        assert response.status_code == 409, response.text


class Test파일이_정리된_시험:
    """보존기간이 지나 저장소 정리가 파일을 치운 시험 — **막지 않고 알린다**(2026-11-15).

    정리 잡(`tests.services.cleanup_storage`)은 행을 남기고 `source_path` 를 비운다. 그 시험을
    되살리면 곡선 없는 「읽힘」 시험이 돌아오는데, 휴지통은 아무 말이 없었다.
    """

    def _runs(
        self, client: TestClient, db: Session, headers: dict[str, str]
    ) -> tuple[dict[str, Any], Any, Any]:
        """시편 하나에 시험 둘 — 하나는 파일이 그대로, 하나는 정리된 것(`source_path` 빔)."""
        from app.modules.materials.models import Specimen
        from app.modules.tests.definitions import ensure_builtin_test_types
        from app.modules.tests.models import TestRun, TestType

        ensure_builtin_test_types(db)
        made = _tree(client, headers)
        tensile = db.scalar(select(TestType).where(TestType.key == "tensile"))
        assert tensile is not None
        specimen = db.get(Specimen, uuid.UUID(made["specimen"]["id"]))
        assert specimen is not None
        kept, cleaned = (
            TestRun(
                workspace_id=specimen.workspace_id,
                specimen_id=specimen.id,
                test_type_id=tensile.id,
                seq_no=seq,
                record_name=f"CLEANED_{seq}",
                source_path=path,
                source_filename="a.tra",
                status="parsed",
            )
            for seq, path in ((1, "2026/10/x/source/a.tra"), (2, None))
        )
        db.add_all([kept, cleaned])
        db.commit()
        return made, kept, cleaned

    def test_목록과_되살리기가_정리된_시험_수를_말한다(
        self, client: TestClient, db: Session, admin_headers: dict[str, str]
    ) -> None:
        made, _, _ = self._runs(client, db, admin_headers)
        gone = client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )
        assert gone.status_code == 200, gone.text

        row = next(
            one for one in _trash(client, admin_headers) if one["id"] == made["material"]["id"]
        )
        assert row["files_cleaned"] == 1
        assert row["notice"] and "파일이 정리된 시험 1건" in row["notice"]
        assert row["blocked"] is None, "막지 않는다 — 알리기만 한다"

        back = client.post(
            f"/api/trash/material/{made['material']['id']}/restore", headers=admin_headers
        )
        assert back.status_code == 200, back.text
        assert back.json()["counts"].get("시험") == 2
        assert back.json()["files_cleaned"] == 1
        assert "곡선 없는 시험" in back.json()["notice"]

    def test_시험_한_줄도_말하고_파일이_있으면_조용하다(
        self, client: TestClient, db: Session, admin_headers: dict[str, str]
    ) -> None:
        from datetime import UTC, datetime

        _, kept, cleaned = self._runs(client, db, admin_headers)
        now = datetime.now(UTC)
        kept.deleted_at = now
        cleaned.deleted_at = now
        db.commit()

        rows = {one["id"]: one for one in _trash(client, admin_headers)}
        assert rows[str(cleaned.id)]["files_cleaned"] == 1
        assert rows[str(kept.id)]["files_cleaned"] == 0
        assert rows[str(kept.id)]["notice"] is None

        back = client.post(f"/api/trash/test_run/{kept.id}/restore", headers=admin_headers)
        assert back.status_code == 200, back.text
        assert back.json()["files_cleaned"] == 0 and back.json()["notice"] is None


class Test영영_지운다:
    def test_확인_없이는_안_지운다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """창에서 물었더라도 서버가 다시 받는다 — 이 길은 API 로도 열려 있고,
        스크립트가 실수로 부르면 그 데이터는 돌아오지 않는다."""
        made = _tree(client, admin_headers)
        client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        response = client.delete(
            f"/api/trash/specimen/{made['specimen']['id']}", headers=admin_headers
        )
        assert response.status_code == 422, response.text
        assert [
            row for row in _trash(client, admin_headers) if row["id"] == made["specimen"]["id"]
        ], "확인을 안 줬는데 지워졌다"

    def test_확인하면_행이_진짜로_사라진다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        made = _tree(client, admin_headers)
        client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        response = client.delete(
            f"/api/trash/specimen/{made['specimen']['id']}?confirm=true", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        assert not [
            row for row in _trash(client, admin_headers) if row["id"] == made["specimen"]["id"]
        ]
        assert (
            client.get(
                f"/api/specimens/{made['specimen']['id']}", headers=admin_headers
            ).status_code
            == 404
        )

    def test_재료_나무를_통째로_지운다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**실측(2026-08-31)으로 드러난 결함이다.** 시편만 지우는 시험뿐이라
        재료를 통째로 지우는 길이 한 번도 안 걸렸고, 그 길은 언제나 500 이었다 —
        `db.delete` 가 표시만 하고 실제 삭제 순서는 flush 가 정하는데, 시료와
        재료 사이에 ORM 관계가 없어 재료를 먼저 지우려다 FK 가 막았다."""
        made = _tree(client, admin_headers)
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )

        response = client.delete(
            f"/api/trash/material/{made['material']['id']}?confirm=true", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        assert not _trash(client, admin_headers)

    def test_카드가_있는_재료도_통째로_지운다(
        self, client: TestClient, db: Session, admin_headers: dict[str, str]
    ) -> None:
        """**실측(2026-09-05 순환 점검).** 카드를 만든 재료만 영구 삭제가 500 이었다 —
        카드가 재료를 FK 로 가리키는데 나무(재료-시료-시편-시험)에 없어서 재료를
        지우는 순간 FK 가 막았다. 재료가 영영 사라지는데 카드만 남을 이유가 없다."""
        from app.modules.fitting.models import PropertyCard

        made = _tree(client, admin_headers, details="CARD")
        card = PropertyCard(
            material_id=uuid.UUID(made["material"]["id"]),
            orientation="MD",
            label="지워질 카드",
            status="published",
            blocks={"elastic": {"values": {"youngs_modulus": 2e11, "poisson_ratio": 0.3}}},
        )
        db.add(card)
        db.commit()
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )

        response = client.delete(
            f"/api/trash/material/{made['material']['id']}?confirm=true", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        # 몇 장이 함께 갔는지 말한다.
        assert "물성 카드 1건" in response.json()["said"]
        db.expire_all()
        assert db.get(PropertyCard, card.id) is None

    def test_살아_있는_것은_못_지운다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**여기가 제일 위험한 자리다.** 휴지통이 살아 있는 행을 지울 수 있으면,
        그것은 휴지통이 아니라 우회로다."""
        made = _tree(client, admin_headers)
        response = client.delete(
            f"/api/trash/specimen/{made['specimen']['id']}?confirm=true", headers=admin_headers
        )
        assert response.status_code == 409, response.text
        assert (
            client.get(
                f"/api/specimens/{made['specimen']['id']}", headers=admin_headers
            ).status_code
            == 200
        )


class TestPurgeMany:
    """**골라서 한꺼번에 영영 지운다.** 되돌릴 수 없는 자리라 무는 데를 고른다 —
    「여러 개가 지워진다」 보다 **「고르지 않은 것이 안 지워진다」·「겹쳐 골라도
    터지지 않는다」** 가 먼저다."""

    def test_고른_것만_지운다(self, client: TestClient, admin_headers: dict[str, str]) -> None:
        """**제일 위험한 자리다.** 하나를 더 지우면 그것은 돌아오지 않는다."""
        kept = _tree(client, admin_headers)
        gone = _tree(client, admin_headers, details="TD")
        for made in (kept, gone):
            client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        response = client.post(
            "/api/trash/purge",
            json={
                "items": [{"kind": "specimen", "id": gone["specimen"]["id"]}],
                "confirm": True,
            },
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["purged"] == 1

        left = {row["id"] for row in _trash(client, admin_headers)}
        assert gone["specimen"]["id"] not in left
        assert kept["specimen"]["id"] in left, "고르지 않은 것이 지워졌다"

    def test_확인_없이는_안_지운다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        made = _tree(client, admin_headers)
        client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        response = client.post(
            "/api/trash/purge",
            json={"items": [{"kind": "specimen", "id": made["specimen"]["id"]}]},
            headers=admin_headers,
        )
        assert response.status_code == 422, response.text
        assert [
            row for row in _trash(client, admin_headers) if row["id"] == made["specimen"]["id"]
        ], "확인을 안 줬는데 지워졌다"

    def test_위아래를_함께_골라도_터지지_않는다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        """**이것 때문에 서버로 옮겼다.** 화면이 하나씩 부르면 재료를 지운 뒤 시료
        요청이 「없는 행」 으로 터지는데, 그때 재료는 이미 지워져 되돌릴 수 없다."""
        made = _tree(client, admin_headers)
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )

        response = client.post(
            "/api/trash/purge",
            json={
                # **아래를 먼저 적어 보낸다** — 서버가 계층 위부터 정렬하는지 본다.
                "items": [
                    {"kind": "specimen", "id": made["specimen"]["id"]},
                    {"kind": "sample", "id": made["sample"]["id"]},
                    {"kind": "material", "id": made["material"]["id"]},
                ],
                "confirm": True,
            },
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["requested"] == 3
        assert body["purged"] == 1, "재료 하나로 아래가 함께 사라져야 한다"
        assert body["skipped"] == 2

        assert not _trash(client, admin_headers)
        assert (
            client.get(
                f"/api/materials/{made['material']['id']}", headers=admin_headers
            ).status_code
            == 404
        )

    def test_같은_것을_두_번_보내도_한_번만_센다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        made = _tree(client, admin_headers)
        client.delete(f"/api/specimens/{made['specimen']['id']}", headers=admin_headers)

        ref = {"kind": "specimen", "id": made["specimen"]["id"]}
        response = client.post(
            "/api/trash/purge",
            json={"items": [ref, ref], "confirm": True},
            headers=admin_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["requested"] == 1
        assert response.json()["purged"] == 1

    def test_하나라도_못_지우면_전부_되돌린다(
        self, client: TestClient, db: Session, admin: Any, admin_headers: dict[str, str]
    ) -> None:
        """**셋만 지워진 채 오류를 보는 것보다 아무것도 안 지워진 편이 낫다** —
        무엇이 남았는지 다시 세어야 하는 상태를 만들지 않는다.

        **HTTP 로는 못 본다.** 운영에서는 요청마다 세션이 따로라 커밋을 못 하고
        닫히면 그대로 롤백되는데(`get_db`), 시험은 세션 하나를 모든 요청이 나눠
        쓰므로 밀어낸 삭제가 다음 요청에도 보인다. 그래서 운영과 같은 경로 —
        서비스를 직접 부르고 롤백 — 로 확인한다.
        """
        dead = _tree(client, admin_headers)
        alive = _tree(client, admin_headers, details="TD")
        client.delete(f"/api/specimens/{dead['specimen']['id']}", headers=admin_headers)

        with pytest.raises(AppError):
            services.purge_many(
                db,
                [
                    ("specimen", uuid.UUID(dead["specimen"]["id"])),
                    # 살아 있는 것 — 휴지통에 없다
                    ("specimen", uuid.UUID(alive["specimen"]["id"])),
                ],
                actor=admin,
            )
        db.rollback()

        assert [
            row for row in _trash(client, admin_headers) if row["id"] == dead["specimen"]["id"]
        ], "터졌는데 앞엣것이 지워져 있다"

    def test_파일은_커밋_뒤에만_지운다(
        self,
        client: TestClient,
        db: Session,
        admin: Any,
        admin_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """2026-11-15 전반 점검 — 영구 삭제가 파일을 그 자리에서 지워, 뒤에서 터져 롤백되면
        행은 휴지통에 그대로인데 원본 · 곡선 파일은 없었다. 되살려도 곡선을 못 여는 시험이
        된다."""
        from app.modules.materials.models import Specimen
        from app.modules.tests.definitions import ensure_builtin_test_types
        from app.modules.tests.models import TestRun, TestType
        from app.shared import filestore

        ensure_builtin_test_types(db)
        made = _tree(client, admin_headers)
        tensile = db.scalar(select(TestType).where(TestType.key == "tensile"))
        assert tensile is not None
        specimen = db.get(Specimen, uuid.UUID(made["specimen"]["id"]))
        assert specimen is not None
        run = TestRun(
            workspace_id=specimen.workspace_id,
            specimen_id=specimen.id,
            test_type_id=tensile.id,
            seq_no=1,
            record_name="PURGE_FILES",
            source_path="2026/11/x/source/a.tra",
            source_filename="a.tra",
        )
        db.add(run)
        db.commit()
        client.post(
            f"/api/materials/{made['material']['id']}/delete-cascade",
            json={"include_test_runs": True},
            headers=admin_headers,
        )
        removed: list[str] = []
        monkeypatch.setattr(filestore, "delete_dir", removed.append)

        services.purge(db, "material", uuid.UUID(made["material"]["id"]), actor=admin)
        assert removed == [], "커밋 전에 파일을 지웠다"
        db.rollback()
        services.remove_files(db)  # 롤백 뒤에는 적어 둔 것도 없어야 한다
        assert removed == [], "롤백됐는데 파일을 지웠다"

        services.purge(db, "material", uuid.UUID(made["material"]["id"]), actor=admin)
        db.commit()
        services.remove_files(db)
        assert "2026/11/x/source" in removed

    def test_로그인_없이는_못_지운다(self, client: TestClient) -> None:
        response = client.post(
            "/api/trash/purge",
            json={"items": [{"kind": "specimen", "id": str(uuid.uuid4())}], "confirm": True},
        )
        assert response.status_code in (401, 403)

    def test_빈_목록은_받지_않는다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        response = client.post(
            "/api/trash/purge", json={"items": [], "confirm": True}, headers=admin_headers
        )
        assert response.status_code == 422


class Test시험_정의_영구_삭제:
    """**형식이 매달린 시험 정의를 영구 삭제하면 500 이었다**(2026-12-22, 기능 점검 D1).

    지울 때는 시험 수만 보고 영구 삭제는 아무것도 안 봐서 FK 가 막았고, 형식과 함께 골라도
    정의를 먼저 지우려 들어 같은 자리에서 막혔다.
    """

    TYPE: ClassVar[dict[str, Any]] = {
        "key": "purge_probe",
        "label": "영구 삭제 확인",
        "abbr": "PP",
        "parser_key": None,
        "channels": [
            {"key": "strain", "label": "변형률", "dimension": "strain", "si_unit": "1"},
        ],
        "conditions": [],
    }
    FORMAT: ClassVar[dict[str, Any]] = {
        "key": "purge_probe_csv",
        "label": "영구 삭제 확인 CSV",
        "test_type_key": "purge_probe",
        "definition": {
            "match": {"extensions": [".csv"], "header_any": ["Strain"]},
            "columns": {"Strain": {"channel": "strain"}},
        },
        "priority": 10,
    }

    def _made(self, client: TestClient, headers: dict[str, str]) -> str:
        created = client.post("/api/test-types", json=self.TYPE, headers=headers)
        assert created.status_code == 201, created.text
        saved = client.post("/api/formats", json=self.FORMAT, headers=headers)
        assert saved.status_code == 201, saved.text
        gone = client.delete(f"/api/test-types/{self.TYPE['key']}", headers=headers)
        assert gone.status_code == 204, gone.text
        type_id: str = created.json()["id"]
        return type_id

    def _purge(
        self, client: TestClient, headers: dict[str, str], *items: tuple[str, str]
    ) -> Any:
        return client.post(
            "/api/trash/purge",
            json={"items": [{"kind": k, "id": i} for k, i in items], "confirm": True},
            headers=headers,
        )

    def test_형식이_매달려_있으면_무엇인지_말하고_막는다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        type_id = self._made(client, admin_headers)
        response = self._purge(client, admin_headers, ("test_type", type_id))
        assert response.status_code == 409, response.text
        body = response.json()
        assert body["error"]["code"] == "MNX-TRASH-0008"
        assert "형식 1건" in body["error"]["message"]
        assert [row for row in _trash(client, admin_headers) if row["id"] == type_id]

    def test_휴지통의_형식과_함께_고르면_정의를_맨_뒤에_지운다(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        type_id = self._made(client, admin_headers)
        dropped = client.delete(f"/api/formats/{self.FORMAT['key']}", headers=admin_headers)
        assert dropped.status_code == 204, dropped.text
        profile = next(
            row
            for row in _trash(client, admin_headers)
            if row["kind"] == "format_profile" and row["name"] == self.FORMAT["label"]
        )
        # **정의를 먼저 적어 보낸다** — 서버가 형식부터 지우는지 본다.
        response = self._purge(
            client, admin_headers, ("test_type", type_id), ("format_profile", profile["id"])
        )
        assert response.status_code == 200, response.text
        assert response.json()["purged"] == 2
        left = {row["id"] for row in _trash(client, admin_headers)}
        assert type_id not in left and profile["id"] not in left
