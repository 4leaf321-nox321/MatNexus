"""카탈로그에 직접 넣기 — **이관 밖의 물성·재료·값이 들어오고, 규칙이 지켜진다.**

정의의 키는 local. 으로       저쪽 키와 절대 안 겹친다
같은 물성은 또 못 만든다       이름·별칭이 같으면 그 키를 알려 주고 거절
값은 정의 단위로 환산           MPa 로 넣어도 Pa 로 저장 — 1000배 사고를 막는다
차원이 다르면 거절             밀도 자리에 온도를 못 넣는다
출처 없는 값은 없다            원본이 0건으로 지켜 온 불변식
추정값은 tier 4 이고 표지가 붙는다
이관해 온 것은 못 지운다        원본이 정본
직접 넣은 것은 넣은 사람·관리자만 지운다
검산은 직접 넣은 줄을 안 센다   이관 verify 가 늘 불일치를 내면 안 된다
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.accounts.models import User
from app.modules.auth import security
from app.modules.catalog import importer
from app.modules.catalog.models import (
    CatalogDefinition,
    CatalogMaterial,
    CatalogSource,
    CatalogValue,
)
from app.modules.catalog.ontology_models import PropertyAlias
from app.modules.workspaces.models import Workspace

PROPERTY: dict[str, Any] = {
    "name": "습윤 굴곡탄성률",
    "domain": "mechanical",
    "slug": "flexural_modulus_wet",
    "si_unit": "Pa",
    "symbol": "E_f,wet",
    "test_standard": "ISO 178",
    "condition_axes": ["temperature_k"],
}

SOURCE = {"kind": "datasheet", "title": "PA66-GF30 기술자료", "year": 2024}


def member_headers(client: TestClient, db: Session, workspace: Workspace) -> dict[str, str]:
    user = User(
        email="hong",
        password_hash=security.hash_password("member-password-1"),
        display_name="홍길동",
        status="active",
        home_workspace_id=workspace.id,
    )
    db.add(user)
    db.commit()
    response = client.post(
        "/api/auth/login", json={"email": "hong", "password": "member-password-1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def imported(db: Session) -> CatalogMaterial:
    """이관해 온 것처럼 — 정의 하나, 재료 하나, 값 하나(mt_id 있음)."""
    db.add(
        CatalogDefinition(
            mt_id=900001,
            key="mechanical.youngs_modulus",
            name="탄성계수",
            domain="mechanical",
            si_unit="Pa",
            value_type="numeric",
        )
    )
    db.add(
        CatalogDefinition(
            mt_id=900002,
            key="physical.density",
            name="밀도",
            domain="physical",
            si_unit="kg/m3",
            value_type="numeric",
        )
    )
    material = CatalogMaterial(mt_id=900003, name="PA66-GF30", category="polymer")
    db.add(material)
    db.flush()
    db.add(
        CatalogValue(
            mt_id=900004,
            material_id=material.id,
            property_key="mechanical.youngs_modulus",
            value_num=9.0e9,
            unit="Pa",
            quality_tier=2,
        )
    )
    db.commit()
    return material


def make_property(client: TestClient, headers: dict[str, str], **override: Any) -> Any:
    return client.post(
        "/api/catalog/properties", json={**PROPERTY, **override}, headers=headers
    )


def make_value(
    client: TestClient, headers: dict[str, str], material_id: str, **override: Any
) -> Any:
    body = {
        "property_key": "mechanical.youngs_modulus",
        "value_num": 9.4,
        "unit": "GPa",
        "method": "handbook",
        "quality_tier": 2,
        "source": SOURCE,
        "source_detail": "표 2",
        **override,
    }
    return client.post(
        f"/api/catalog/materials/{material_id}/values", json=body, headers=headers
    )


class Test정의:
    def test_키는_local_로_시작하고_단위는_정본으로(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        made = make_property(client, admin_headers, si_unit="Pa")
        assert made.status_code == 201, made.text
        body = made.json()
        assert body["key"] == "local.mechanical.flexural_modulus_wet"
        assert body["origin"] == "local"
        assert body["created_by"] == "시스템 관리자"
        assert body["si_unit"] == "Pa"

        # 사전과 매핑 표에 local 로 실린다.
        entry = next(
            one
            for one in client.get(
                "/api/catalog/properties/dictionary", headers=admin_headers
            ).json()["properties"]
            if one["key"] == body["key"]
        )
        assert entry["origin"] == "local"

    def test_이름이_같은_물성은_또_못_만든다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        dup = make_property(client, admin_headers, name="탄성계수", slug="modulus_again")
        assert dup.status_code == 409, dup.text
        assert dup.json()["error"]["code"] == "MNX-CATALOG-0037"
        assert "mechanical.youngs_modulus" in dup.json()["error"]["message"]

    def test_별칭이_같아도_못_만든다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        db.add(
            PropertyAlias(
                property_key="mechanical.youngs_modulus",
                alias="영률",
                normalized="영률",
                source="manual",
            )
        )
        db.commit()
        dup = make_property(client, admin_headers, name="영률", slug="young")
        assert dup.status_code == 409, dup.text

    def test_모르는_단위와_도메인은_거절(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        refused = make_property(client, admin_headers, si_unit="furlong")
        assert refused.status_code == 422
        # 받을 수 있는 눈금을 함께 말한다 — 「SI 정본으로」 만 들으면 경도는 갈 데가 없다.
        assert "IRHD" in refused.json()["error"]["message"]
        assert make_property(client, admin_headers, domain="magic").status_code == 422
        assert make_property(client, admin_headers, slug="Flex Mod").status_code == 422

    @pytest.mark.parametrize(
        ("given", "stored"), [("IRHD", "IRHD"), ("irhd", "IRHD"), ("Shore A", "ShoreA")]
    )
    def test_눈금은_그_기호로_만든다(
        self,
        client: TestClient,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
        given: str,
        stored: str,
    ) -> None:
        """사용자 보고(2026-10-20): 쇼어 경도는 ShoreA 로 있는데 IRHD 만 「단위표에
        없습니다」 로 거절돼, 단위 1 에 기호 IRHD 로 만들 수밖에 없었다 — 값 목록에서 둘의
        표시가 갈렸다."""
        made = make_property(
            client, admin_headers, name="고무 경도 IRHD", slug="hardness_irhd", si_unit=given
        )
        assert made.status_code == 201, made.text
        assert made.json()["si_unit"] == stored

    def test_미리보기는_만들_때와_같은_검사를_하고_남기지_않는다(
        self,
        client: TestClient,
        db: Session,
        workspace: Workspace,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        """AI 의 미리보기가 서버에 묻지 않아, 미리보기는 통과하고 실제 생성에서 단위로 거절되는
        일이 있었다(사용자 보고, 2026-10-20). 미리보기는 생성 코드를 그대로 돌리고 되돌린다."""
        body = {
            **PROPERTY,
            "name": "고무 경도 IRHD",
            "slug": "hardness_irhd",
            "si_unit": "irhd",
        }
        seen = client.post("/api/catalog/properties/preview", json=body, headers=admin_headers)
        assert seen.status_code == 200, seen.text
        assert seen.json()["key"] == "local.mechanical.hardness_irhd"
        assert seen.json()["si_unit"] == "IRHD"
        assert seen.json()["scale"] is True
        # **남기지 않는다** — 미리 본 뒤 같은 것을 만들어도 「이미 있다」 가 아니다.
        made = client.post("/api/catalog/properties", json=body, headers=admin_headers)
        assert made.status_code == 201, made.text

        # 만들 때와 **같은 거절**을 한다.
        bad = client.post(
            "/api/catalog/properties/preview",
            json={**body, "slug": "other", "name": "다른 것", "si_unit": "furlong"},
            headers=admin_headers,
        )
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "MNX-CATALOG-0036"
        dup = client.post(
            "/api/catalog/properties/preview",
            json={**PROPERTY, "name": "탄성계수", "slug": "again"},
            headers=admin_headers,
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "MNX-CATALOG-0037"
        member = member_headers(client, db, workspace)
        assert (
            client.post(
                "/api/catalog/properties/preview", json=body, headers=member
            ).status_code
            == 403
        )

    def test_관리자만_만든다(
        self,
        client: TestClient,
        db: Session,
        workspace: Workspace,
        imported: CatalogMaterial,
    ) -> None:
        headers = member_headers(client, db, workspace)
        assert make_property(client, headers).status_code == 403

    def test_직접_만든_정의만_지우고_걸린_것이_있으면_못_지운다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        key = make_property(client, admin_headers).json()["key"]
        gone = client.delete(f"/api/catalog/properties/{key}", headers=admin_headers)
        assert gone.status_code == 204
        # 이관해 온 것은 못 지운다.
        kept = client.delete(
            "/api/catalog/properties/mechanical.youngs_modulus", headers=admin_headers
        )
        assert kept.status_code == 422
        assert kept.json()["error"]["code"] == "MNX-CATALOG-0039"
        # 값이 걸린 local 정의도 못 지운다.
        key = make_property(client, admin_headers).json()["key"]
        make_value(client, admin_headers, str(imported.id), property_key=key)
        held = client.delete(f"/api/catalog/properties/{key}", headers=admin_headers)
        assert held.status_code == 409
        assert "값" in held.json()["error"]["message"]


class Test값:
    def test_눈금_물성은_그_눈금으로만_받고_미리보기도_같다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        """IRHD 경도에 쇼어 A 값을 넣으면 거절 — 환산할 수 없는 눈금이다. 미리보기도 같은
        거절을 한다(전에는 「환산해 저장」 이라 말하고 통과했다)."""
        key = make_property(
            client, admin_headers, name="고무 경도 IRHD", slug="hardness_irhd", si_unit="IRHD"
        ).json()["key"]
        url = f"/api/catalog/materials/{imported.id}/values"
        body = {
            "property_key": key,
            "value_num": 55,
            "unit": "ShoreA",
            "method": "handbook",
            "quality_tier": 2,
            "source": SOURCE,
        }
        before = db.scalar(select(func.count()).select_from(CatalogValue))

        wrong = client.post(f"{url}/preview", json=body, headers=admin_headers)
        assert wrong.status_code == 422, wrong.text
        assert wrong.json()["error"]["code"] == "MNX-CATALOG-0044"
        assert client.post(url, json=body, headers=admin_headers).status_code == 422

        right = client.post(
            f"{url}/preview", json={**body, "unit": "irhd"}, headers=admin_headers
        )
        assert right.status_code == 200, right.text
        assert right.json()["unit"] == "IRHD" and right.json()["value_num"] == 55
        # **남기지 않는다** — 값도 출처도.
        db.expire_all()
        assert db.scalar(select(func.count()).select_from(CatalogValue)) == before
        assert db.scalar(select(func.count()).select_from(CatalogSource)) == 0

    def test_다른_단위로_넣어도_정의_단위로_저장된다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        made = make_value(client, admin_headers, str(imported.id), value_num=9.4, unit="GPa")
        assert made.status_code == 201, made.text
        body = made.json()
        assert body["value"]["unit"] == "Pa"
        assert body["value"]["value_num"] == pytest.approx(9.4e9)
        assert body["value"]["origin"] == "local"
        assert body["value"]["created_by"] == "시스템 관리자"
        assert body["value"]["source"]["title"] == "PA66-GF30 기술자료"
        assert "GPa" in body["converted"] and "Pa" in body["converted"]

        # 상세에 이관해 온 값과 나란히 서고, 구별된다.
        detail = client.get(
            f"/api/catalog/materials/{imported.id}", headers=admin_headers
        ).json()
        origins = {one["origin"] for one in detail["values"]}
        assert origins == {"catalog", "local"}

    def test_불확도도_같은_배율로_옮긴다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        """전에는 `9.4 ± 0.2 GPa` 가 `9.4e9 ± 0.2 Pa` 로 저장됐다(2026-10-04)."""
        made = make_value(
            client, admin_headers, str(imported.id), value_num=9.4, unit="GPa", uncertainty=0.2
        )
        assert made.status_code == 201, made.text
        assert made.json()["value"]["uncertainty"] == pytest.approx(0.2e9)

    def test_차원이_다르면_거절(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        bad = make_value(client, admin_headers, str(imported.id), value_num=300, unit="K")
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "MNX-CATALOG-0044"
        none = make_value(client, admin_headers, str(imported.id), unit=None)
        assert none.status_code == 422

    def test_출처_없는_값은_없다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        bad = make_value(client, admin_headers, str(imported.id), source={"kind": "web"})
        assert bad.status_code == 422
        assert bad.json()["error"]["code"] == "MNX-CATALOG-0043"

    def test_같은_출처는_한_번만_만든다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        make_value(client, admin_headers, str(imported.id), value_num=9.0, unit="GPa")
        make_value(client, admin_headers, str(imported.id), value_num=9.2, unit="GPa")
        make_value(
            client,
            admin_headers,
            str(imported.id),
            value_num=9.3,
            unit="GPa",
            source={"kind": "journal", "doi": "10.1000/xyz", "title": "다른 논문"},
        )
        make_value(
            client,
            admin_headers,
            str(imported.id),
            value_num=9.5,
            unit="GPa",
            source={"kind": "journal", "doi": "10.1000/XYZ"},
        )
        assert db.scalar(select(CatalogSource).where(CatalogSource.year == 2024)) is not None
        assert len(db.scalars(select(CatalogSource)).all()) == 2

    def test_값을_지우면_아무도_안_가리키는_직접_만든_출처도_지워진다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        """출처는 여러 값이 나눠 쓴다 — 마지막 값이 사라질 때만 같이 사라진다."""
        first = make_value(client, admin_headers, str(imported.id)).json()["value"]["id"]
        second = make_value(client, admin_headers, str(imported.id)).json()["value"]["id"]
        client.delete(f"/api/catalog/values/{first}", headers=admin_headers)
        assert db.scalar(select(CatalogSource).where(CatalogSource.year == 2024)) is not None
        client.delete(f"/api/catalog/values/{second}", headers=admin_headers)
        db.expire_all()
        assert db.scalar(select(CatalogSource).where(CatalogSource.year == 2024)) is None

    def test_이관해_온_출처는_값이_없어도_남는다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        db.add(CatalogSource(mt_id=900010, kind="book", title="핸드북", year=1999))
        db.commit()
        made = make_value(
            client,
            admin_headers,
            str(imported.id),
            source={"kind": "book", "title": "핸드북", "year": 1999},
        ).json()["value"]
        assert made["source"]["title"] == "핸드북"
        client.delete(f"/api/catalog/values/{made['id']}", headers=admin_headers)
        db.expire_all()
        assert (
            db.scalar(select(CatalogSource).where(CatalogSource.mt_id == 900010)) is not None
        )

    def test_추정값은_tier_4_이고_가정_표지가_붙는다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        wrong = make_value(
            client, admin_headers, str(imported.id), method="estimated", quality_tier=2
        )
        assert wrong.status_code == 422
        assert wrong.json()["error"]["code"] == "MNX-CATALOG-0045"
        made = make_value(
            client, admin_headers, str(imported.id), method="estimated", quality_tier=4
        )
        assert made.status_code == 201, made.text
        assert made.json()["value"]["conditions"]["assumption"] is True

    def test_넣은_사람과_관리자만_지우고_이관해_온_값은_못_지운다(
        self,
        client: TestClient,
        db: Session,
        workspace: Workspace,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        hong = member_headers(client, db, workspace)
        mine = make_value(client, hong, str(imported.id)).json()["value"]["id"]
        theirs = make_value(client, admin_headers, str(imported.id)).json()["value"]["id"]
        assert client.delete(f"/api/catalog/values/{theirs}", headers=hong).status_code == 403
        assert client.delete(f"/api/catalog/values/{mine}", headers=hong).status_code == 204
        assert (
            client.delete(f"/api/catalog/values/{theirs}", headers=admin_headers).status_code
            == 204
        )
        imported_value = db.scalar(select(CatalogValue).where(CatalogValue.mt_id == 900004))
        assert imported_value is not None
        kept = client.delete(f"/api/catalog/values/{imported_value.id}", headers=admin_headers)
        assert kept.status_code == 422
        assert kept.json()["error"]["code"] == "MNX-CATALOG-0039"


class Test재료:
    def test_만들고_값을_달고_같은_이름은_거절(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        made = client.post(
            "/api/catalog/materials",
            json={"name": "PA66-GF50", "category": "polymer", "manufacturer": "시험사"},
            headers=admin_headers,
        )
        assert made.status_code == 201, made.text
        assert made.json()["origin"] == "local"
        material_id = made.json()["id"]
        dup = client.post(
            "/api/catalog/materials",
            json={"name": "pa66-gf30", "category": "polymer"},
            headers=admin_headers,
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["details"]["catalog_material_id"] == str(imported.id)
        bad = client.post(
            "/api/catalog/materials",
            json={"name": "X", "category": "unobtainium"},
            headers=admin_headers,
        )
        assert bad.status_code == 422

        # 값이 달리면 못 지우고, 값을 지우면 지워진다.
        value_id = make_value(client, admin_headers, material_id).json()["value"]["id"]
        held = client.delete(f"/api/catalog/materials/{material_id}", headers=admin_headers)
        assert held.status_code == 409
        client.delete(f"/api/catalog/values/{value_id}", headers=admin_headers)
        gone = client.delete(f"/api/catalog/materials/{material_id}", headers=admin_headers)
        assert gone.status_code == 204
        kept = client.delete(f"/api/catalog/materials/{imported.id}", headers=admin_headers)
        assert kept.status_code == 422


class Test이관과_공존:
    def test_검산은_직접_넣은_줄을_안_센다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        """이관 verify 가 원본 행수와 견줄 때 local 줄이 섞이면 늘 불일치다."""
        make_property(client, admin_headers)
        make_value(client, admin_headers, str(imported.id))
        con = sqlite3.connect(":memory:")
        con.executescript(
            """
            create table property_definition(id);
            create table source(id);
            create table material(id);
            create table property_value(id, source_id, quality_tier);
            insert into property_definition values (1), (2);
            insert into material values (1);
            insert into property_value values (1, NULL, 2);
            """
        )
        assert importer.verify(db, con) == []


class Test폐기:
    """**키는 지우지 않고 폐기한다.** 값·매핑이 걸린 키, 사전이 이미 나간 키를 물리는 길.

    폐기되면: 새 값을 못 달고 · 채우기에서 빠지고 · 이름 풀기에서 뒤로 밀리며 후속 키를
    말하고 · 사전에 표시된다. 후속 키는 실재하고 살아 있어야 한다.
    """

    def _retire(
        self, client: TestClient, headers: dict[str, str], key: str, **body: Any
    ) -> Any:
        return client.post(
            f"/api/catalog/properties/{key}/deprecate", json=body, headers=headers
        )

    def test_폐기하면_새_값을_못_달고_후속_키를_말한다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        old = make_property(
            client, admin_headers, name="옛 굴곡탄성률", slug="flex_old"
        ).json()
        new = make_property(client, admin_headers, name="굴곡탄성률", slug="flex_new").json()
        make_value(client, admin_headers, str(imported.id), property_key=old["key"])

        retired = self._retire(
            client, admin_headers, old["key"], superseded_by=new["key"], note="이름을 바꿈"
        )
        assert retired.status_code == 200, retired.text
        assert retired.json()["deprecated"] is True
        assert retired.json()["superseded_by"] == new["key"]

        blocked = make_value(client, admin_headers, str(imported.id), property_key=old["key"])
        assert blocked.status_code == 422
        assert blocked.json()["error"]["code"] == "MNX-CATALOG-0049"
        assert new["key"] in blocked.json()["error"]["message"]

        # 이름을 풀면 뒤로 밀리고, 폐기·후속이 붙는다.
        got = client.get(
            "/api/catalog/properties/resolve",
            params={"q": "굴곡탄성률"},
            headers=admin_headers,
        ).json()
        keys = [one["key"] for one in got["candidates"]]
        assert keys.index(new["key"]) < keys.index(old["key"])
        stale = next(one for one in got["candidates"] if one["key"] == old["key"])
        assert stale["deprecated"] is True and stale["superseded_by"] == new["key"]
        assert any("폐기" in note for note in stale["notes"])

        # 사전과 매핑 표에 실린다.
        entry = next(
            one
            for one in client.get(
                "/api/catalog/properties/dictionary", headers=admin_headers
            ).json()["properties"]
            if one["key"] == old["key"]
        )
        assert entry["deprecated"] is True and entry["superseded_by"] == new["key"]

        # 같은 이름으로 또 만들면 후속 키를 가리킨다.
        dup = make_property(client, admin_headers, name="옛 굴곡탄성률", slug="flex_again")
        assert dup.status_code == 409 and dup.json()["error"]["details"]["key"] == new["key"]

        # 되돌리기.
        back = client.delete(
            f"/api/catalog/properties/{old['key']}/deprecate", headers=admin_headers
        )
        assert back.status_code == 200 and back.json()["deprecated"] is False

    def test_후속_키는_실재하고_살아_있어야_한다(
        self, client: TestClient, admin_headers: dict[str, str], imported: CatalogMaterial
    ) -> None:
        a = make_property(client, admin_headers, name="A 물성", slug="a_prop").json()["key"]
        b = make_property(client, admin_headers, name="B 물성", slug="b_prop").json()["key"]
        assert self._retire(client, admin_headers, a, superseded_by=a).status_code == 422
        assert (
            self._retire(client, admin_headers, a, superseded_by="local.x.nope").status_code
            == 422
        )
        assert self._retire(client, admin_headers, b, superseded_by=None).status_code == 200
        # 폐기된 키를 후속으로 못 둔다.
        chained = self._retire(client, admin_headers, a, superseded_by=b)
        assert chained.status_code == 422
        assert chained.json()["error"]["code"] == "MNX-CATALOG-0048"

    def test_폐기된_키는_채우기_목록에서_빠진다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        from app.modules.catalog.ontology_models import PropertyLink
        from app.modules.vocabulary.models import Vocabulary, VocabularyTerm

        axis = db.scalar(select(Vocabulary).where(Vocabulary.slug == "property_item"))
        assert axis is not None
        term = VocabularyTerm(
            vocabulary_id=axis.id,
            value="탄성계수",
            normalized="탄성계수",
            attributes={"dimension": "stress"},
        )
        db.add(term)
        db.flush()
        db.add(
            PropertyLink(
                property_key="mechanical.youngs_modulus", term_id=term.id, kind="same_as"
            )
        )
        db.commit()
        before = client.get("/api/catalog/properties/adoptable", headers=admin_headers).json()
        assert any(one["property_key"] == "mechanical.youngs_modulus" for one in before)
        self._retire(client, admin_headers, "mechanical.youngs_modulus")
        after = client.get("/api/catalog/properties/adoptable", headers=admin_headers).json()
        assert not any(one["property_key"] == "mechanical.youngs_modulus" for one in after)

    def test_관리자만_폐기한다(
        self, client: TestClient, db: Session, workspace: Workspace, imported: CatalogMaterial
    ) -> None:
        hong = member_headers(client, db, workspace)
        assert self._retire(client, hong, "mechanical.youngs_modulus").status_code == 403


class Test옮기기:
    """폐기된 키에 걸린 것을 후속 키로 — **관리자가 누르고, 직접 넣은 값만, 단위는 환산.**"""

    def test_미리보기_뒤_옮기고_이관해_온_값은_남는다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        old = make_property(
            client, admin_headers, name="옛 탄성계수(MPa)", slug="e_old", si_unit="MPa"
        ).json()["key"]
        new = "mechanical.youngs_modulus"  # 이관해 온 키, 단위 Pa
        made = make_value(
            client,
            admin_headers,
            str(imported.id),
            property_key=old,
            value_num=210,
            unit="GPa",
            uncertainty=5,
        ).json()["value"]
        assert made["unit"] == "MPa" and made["value_num"] == pytest.approx(210_000)
        assert made["uncertainty"] == pytest.approx(5_000)
        client.post(
            f"/api/catalog/properties/{old}/aliases",
            json={"alias": "E_old"},
            headers=admin_headers,
        )

        # 폐기 전에는 못 옮긴다.
        early = client.post(
            f"/api/catalog/properties/{old}/migrate", json={}, headers=admin_headers
        )
        assert early.status_code == 422 and early.json()["error"]["code"] == "MNX-CATALOG-0050"

        client.post(
            f"/api/catalog/properties/{old}/deprecate",
            json={"superseded_by": new},
            headers=admin_headers,
        )
        plan = client.post(
            f"/api/catalog/properties/{old}/migrate", json={}, headers=admin_headers
        ).json()
        assert plan["dry_run"] is True
        assert plan == {
            **plan,
            "to_key": new,
            "values": 1,
            "values_imported": 0,
            "links": 0,
            "aliases": 1,
            "converted": "MPa → Pa",
        }
        # 미리보기는 아무것도 안 바꾼다.
        db.expire_all()
        untouched = db.scalar(
            select(CatalogValue).where(CatalogValue.id == uuid.UUID(made["id"]))
        )
        assert untouched is not None and untouched.property_key == old

        done = client.post(
            f"/api/catalog/properties/{old}/migrate",
            json={"dry_run": False},
            headers=admin_headers,
        ).json()
        assert done["dry_run"] is False and done["values"] == 1
        db.expire_all()
        moved = db.scalar(select(CatalogValue).where(CatalogValue.id == uuid.UUID(made["id"])))
        assert moved is not None
        assert moved.property_key == new
        assert moved.unit == "Pa" and moved.value_num == pytest.approx(210e9)
        assert moved.uncertainty == pytest.approx(5e9), "불확도도 같은 배율로 옮긴다"
        alias = db.scalar(select(PropertyAlias).where(PropertyAlias.alias == "E_old"))
        assert alias is not None and alias.property_key == new

        # 이관해 온 값은 어디로도 안 간다 — 옛 키(이관)를 폐기해도 값은 못 옮긴다.
        client.post(
            f"/api/catalog/properties/{new}/deprecate",
            json={"superseded_by": "physical.density"},
            headers=admin_headers,
        )
        # 차원이 달라 거절.
        wrong = client.post(
            f"/api/catalog/properties/{new}/migrate", json={}, headers=admin_headers
        )
        assert wrong.status_code == 422 and "차원" in wrong.json()["error"]["message"]


class Test받아_간_값은_못_지운다:
    def test_사내가_받아_간_값은_한_건도_못_지운다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        imported: CatalogMaterial,
    ) -> None:
        """2026-11-28 전반 점검: 반입 묶음 삭제는 받아 간 값을 막는데, 넣은 사람이면 누구나
        쓰는 한 건 삭제는 그대로 지워 선언 물성의 근거가 없는 값을 가리켰다."""
        from app.modules.materials.models import Material

        made = make_value(client, admin_headers, str(imported.id)).json()["value"]
        mine = Material(
            record_name="받아 간 사내 재료", family="Metal", category="Steel", grade="SPCC"
        )
        mine.declared_properties = [
            {
                "item": "항복강도",
                "catalog": {"value_ids": [made["id"]], "tier": 2},
                "points": [],
            }
        ]
        db.add(mine)
        db.commit()

        refused = client.delete(f"/api/catalog/values/{made['id']}", headers=admin_headers)
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "MNX-CATALOG-0082"
        assert "받아 간 사내 재료" in refused.json()["error"]["message"]
        db.expire_all()
        assert db.get(CatalogValue, uuid.UUID(made["id"])) is not None

        mine.declared_properties = []
        db.commit()
        done = client.delete(f"/api/catalog/values/{made['id']}", headers=admin_headers)
        assert done.status_code == 204, done.text
