"""물성 지도 — **이 재료에 어떤 물성이 어떤 조건에 어떤 등급으로 있나.**

무는 것이 넷이다.

    세 세계가 같은 줄 모양으로 선다     시험 · 선언 · 이어진 문헌값이 물성 키 하나 아래 모인다
    조건이 표준 키로 붙는다            시험 80 °C 와 문헌 temperature_c 80 이 같은 온도로
    안 이어진 것은 사라지지 않는다      공용어에 없는 항목은 unmapped 에 — 없는 줄 알면 안 된다
    넣은 E 는 시험이 아니다            처리에서 직접 넣은 탄성계수는 지도의 시험 줄도,
                                       값 검색의 사내 실측도 아니다
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_condition_search import KEY, _catalog, _measured
from test_condition_search import (
    yield_def as yield_def,
)
from test_viscoelastic_api import _dma_run, _sibling_run

from app.modules.catalog.models import CatalogDefinition, CatalogLink, CatalogMaterial
from app.modules.catalog.ontology_models import PropertyLink
from app.modules.materials.models import Material
from app.modules.viscoelastic.models import ModulusTable
from app.modules.workspaces.models import Workspace
from app.shared.coverage import TABLE_ROWS_ON_MAP


def _fetch(client: TestClient, headers: dict[str, str], material_id: Any) -> dict[str, Any]:
    got = client.get(f"/api/materials/{material_id}/property-coverage", headers=headers)
    assert got.status_code == 200, got.text
    body: dict[str, Any] = got.json()
    return body


def test_세_세계가_한_물성_아래_모인다(
    client: TestClient,
    db: Session,
    admin_headers: dict[str, str],
    workspace: Workspace,
    yield_def: CatalogDefinition,
) -> None:
    material = _measured(
        db, workspace, name="MAP", temperature_k=353.15, values=[300e6, 310e6, 305e6]
    )
    # 선언 물성 — 공용어에 안 이어진 항목 하나(「경도」)와, 이어진 항목은 없다(사전 비움).
    material.declared_properties = [
        {
            "item": "경도",
            "source": "millsheet",
            "reference": "성적서 #1",
            "points": [{"value_si": 200.0, "temperature_k": 296.15}],
        }
    ]
    db.commit()
    _catalog(db, name="LIT", value=500e6, conditions={"temperature_c": 80}, tier=2)
    lit = db.scalar(select(CatalogMaterial).where(CatalogMaterial.name == "LIT"))
    assert lit is not None
    db.add(CatalogLink(material_id=material.id, catalog_material_id=lit.id))
    db.commit()

    body = _fetch(client, admin_headers, material.id)
    rows = {one["key"]: one for one in body["properties"]}
    assert KEY in rows
    row = rows[KEY]
    assert row["name"] == "항복강도" and row["si_unit"] == "Pa"
    by_origin = {one["origin"]: one for one in row["entries"]}
    # 시험 — 표본 셋을 한 줄로, 등급 1, 조건은 표준 키로.
    measured = by_origin["measured"]
    assert measured["count"] == 3 and measured["tier"] == 1
    assert abs(measured["conditions"]["temperature"] - 353.15) < 0.1  # 0.1 K 로 묶인다
    assert measured["ref_kind"] == "test_run"
    # 문헌 — temperature_c 80 이 같은 온도(K)로.
    catalog = by_origin["catalog"]
    assert catalog["tier"] == 2 and catalog["ref_label"] == "LIT"
    assert abs(catalog["conditions"]["temperature"] - 353.15) < 1e-6
    # 안 이어진 선언 항목은 사라지지 않고 이름이 남는다.
    assert body["unmapped"]["items"] == ["경도"]
    # **셈이 함께 온다** — 「잰 값이 정말 있나」 를 다시 묻지 않게.
    counts = body["counts"]
    assert counts["samples"] >= 1 and counts["specimens"] >= 1
    assert counts["test_runs"] == 3 and counts["adopted_results"] == 3
    assert counts["measured"] == 1 and counts["catalog"] == 1


def test_MPa_로_만든_정의의_문헌_값도_SI_로_선다(
    client: TestClient,
    db: Session,
    admin_headers: dict[str, str],
    workspace: Workspace,
    yield_def: CatalogDefinition,
) -> None:
    """2026-11-28 전반 점검: 문헌 값을 정의의 단위(MPa) 숫자 그대로 `value_si` 에 넣어, 같은
    줄의 사내 값(Pa)과 10⁶ 배 어긋났다. 줄 단위도 SI 기호로 맞춘다."""
    from app.modules.catalog.models import CatalogSource, CatalogValue

    material = _measured(db, workspace, name="MAP_MPA", temperature_k=296.15, values=[1.0])
    db.add(
        CatalogDefinition(
            key="local.mechanical.e_mpa_map",
            domain="mechanical",
            name="시험용 MPa 탄성률",
            si_unit="MPa",
            value_type="numeric",
        )
    )
    owner = CatalogMaterial(name="MPA_LIT", category="metal")
    paper = CatalogSource(kind="journal", title="MPa 로 적은 논문")
    db.add_all([owner, paper])
    db.flush()
    db.add(
        CatalogValue(
            material_id=owner.id,
            property_key="local.mechanical.e_mpa_map",
            value_num=210000.0,
            unit="MPa",
            quality_tier=2,
            source_id=paper.id,
            method="measured",
        )
    )
    db.add(CatalogLink(material_id=material.id, catalog_material_id=owner.id))
    db.commit()

    rows = {
        one["key"]: one for one in _fetch(client, admin_headers, material.id)["properties"]
    }
    row = rows["local.mechanical.e_mpa_map"]
    assert row["si_unit"] == "Pa"
    (entry,) = row["entries"]
    assert entry["value_si"] == pytest.approx(2.1e11)
    # SI 로 만든 정의는 표기를 그대로 둔다.
    assert rows[KEY]["si_unit"] == "Pa"


def test_아무것도_없는_재료는_빈_지도를_준다(
    client: TestClient, db: Session, admin_headers: dict[str, str]
) -> None:
    bare = Material(record_name="빈재료", family="Metal", category="Steel", grade="X")
    db.add(bare)
    db.commit()
    body = _fetch(client, admin_headers, bare.id)
    assert body["properties"] == [] and body["unmapped"] == {}
    # **「없다」 가 셈으로도 말해진다**(2026-09-18). 기준선 4차에서 AI 가 빈 지도를
    # 받고도 `list_test_runs`·`get_statistics`·`get_material` 로 다섯 번을 더 불러
    # 「정말 없나」 를 확인했다 — 지도만 봐서는 「없다」 와 「안 이어졌다」 가 안 갈렸다.
    assert body["counts"] == {
        "samples": 0,
        "specimens": 0,
        "test_runs": 0,
        "adopted_results": 0,
        "measured": 0,
        "internal": 0,
        "catalog": 0,
    }


class Test온도별_탄성률_표:
    """**DMA 온도별 E′ 가 지도에 선다**(2026-10-22) — 온도 · 주파수가 조건이다.

    v1.285.0 보고로 점탄성 탭에 표를 만들었는데, 그 값이 물성 지도에는 안 섰다 — 지도만 보면
    E′ 를 잰 적이 없는 재료였다.
    """

    def _tables(
        self, client: TestClient, db: Session, headers: dict[str, str], count: int
    ) -> tuple[str, float, list[dict[str, Any]]]:
        first = _dma_run(client, db, headers, grade="MAPVE")
        material_id = client.get(f"/api/test-runs/{first['id']}", headers=headers).json()[
            "material_id"
        ]
        runs = [
            first,
            *(_sibling_run(client, db, headers, material_id) for _ in range(count - 1)),
        ]
        sweeps = client.get(
            f"/api/viscoelastic/runs/{first['id']}/sweeps", headers=headers
        ).json()["items"]
        low = max(one["minimum_frequency_hz"] for one in sweeps)
        high = min(one["maximum_frequency_hz"] for one in sweeps)
        frequency = float((low * high) ** 0.5)
        tables = []
        for run in runs:
            made = client.post(
                f"/api/viscoelastic/runs/{run['id']}/modulus-tables",
                json={"frequency_hz": frequency},
                headers=headers,
            )
            assert made.status_code == 201, made.text
            tables.append(made.json())
        return material_id, frequency, tables

    def test_시편끼리_온도마다_평균해_조건과_함께_선다(
        self, client: TestClient, db: Session, admin_headers: dict[str, str]
    ) -> None:
        material_id, frequency, tables = self._tables(client, db, admin_headers, 3)
        # 첫 시험에 같은 주파수의 표를 한 번 더 — **시험마다 가장 최근 표 하나**만 센다.
        again = client.post(
            f"/api/viscoelastic/runs/{tables[0]['test_run_id']}/modulus-tables",
            json={"frequency_hz": frequency},
            headers=admin_headers,
        )
        assert again.status_code == 201, again.text
        # 둘째 시편의 E′ 를 1.2 배로 — 평균이 보이게. 셋째는 전단(G′)으로 잰 표로 바꾼다.
        second = db.get(ModulusTable, uuid.UUID(tables[1]["id"]))
        third = db.get(ModulusTable, uuid.UUID(tables[2]["id"]))
        assert second is not None and third is not None
        second.rows = [{**one, "storage_pa": one["storage_pa"] * 1.2} for one in second.rows]
        third.modulus_basis = "G"
        db.commit()

        body = _fetch(client, admin_headers, material_id)
        rows = {one["key"]: one for one in body["properties"]}
        storage = rows["mechanical.storage_modulus"]["entries"]
        mine = tables[0]["rows"]
        assert len(storage) == len(mine)
        coldest = min(storage, key=lambda one: one["conditions"]["temperature"])
        # 시편 둘(같은 시험의 두 표를 둘로 세지 않고, G′ 는 E′ 로 세지 않는다).
        assert coldest["count"] == 2
        assert coldest["value_si"] == pytest.approx(mine[0]["storage_pa"] * 1.1)
        assert coldest["conditions"]["temperature"] == pytest.approx(
            mine[0]["temperature_k"], abs=0.05
        )
        assert coldest["conditions"]["frequency"] == pytest.approx(frequency, rel=1e-2)
        assert coldest["origin"] == "measured" and coldest["ref_kind"] == "test_run"
        assert coldest["method"] == "온도별 탄성률 표"
        # tan δ 는 E 든 G 든 같다 — 셋 다 센다.
        tangent = rows["mechanical.loss_tangent"]["entries"]
        assert max(one["count"] for one in tangent) == 3
        # **채택이 없어도 잰 값이 있다** — 「없다」 는 measured 가 답한다.
        assert body["counts"]["adopted_results"] == 0
        assert body["counts"]["measured"] > 0

    def test_긴_표는_양끝을_남기고_솎는다(
        self, client: TestClient, db: Session, admin_headers: dict[str, str]
    ) -> None:
        material_id, _, tables = self._tables(client, db, admin_headers, 1)
        stored = db.get(ModulusTable, uuid.UUID(tables[0]["id"]))
        assert stored is not None
        # 승온 램프처럼 50줄 — 지도에는 20줄만, 양 끝 온도는 남는다.
        stored.rows = [
            {"temperature_k": 250.0 + index, "storage_pa": 1e9 - index * 1e7, "loss_pa": None}
            for index in range(50)
        ]
        db.commit()
        body = _fetch(client, admin_headers, material_id)
        storage = {one["key"]: one for one in body["properties"]}[
            "mechanical.storage_modulus"
        ]["entries"]
        assert len(storage) == TABLE_ROWS_ON_MAP
        temperatures = sorted(one["conditions"]["temperature"] for one in storage)
        assert temperatures[0] == pytest.approx(250.0) and temperatures[-1] == pytest.approx(
            299.0
        )
        assert storage[0]["method"] == f"온도별 탄성률 표 · 50줄 중 {TABLE_ROWS_ON_MAP}줄"


# --- 처리에서 넣은 탄성계수 -----------------------------------------------------------------

E_KEY = "mechanical.youngs_modulus"
DECLARED = {"method": "manual", "manual_modulus": "@declared_youngs_modulus"}


def _e_runs(
    db: Session, workspace: Workspace, *, name: str, made: list[tuple[dict[str, Any], float]]
) -> Material:
    """인장 시험마다 채택된 결과 하나 — 탄성계수 단계의 옵션과 그 결과의 E 만 다르다."""
    from app.modules.materials.models import Sample, Specimen
    from app.modules.processing.models import ProcessingResult
    from app.modules.tests.definitions import ensure_builtin_test_types
    from app.modules.tests.models import TestRun, TestType

    ensure_builtin_test_types(db)
    tensile = db.scalar(select(TestType).where(TestType.key == "tensile"))
    assert tensile is not None
    material = Material(record_name=name, family="Metal", category="Steel", grade=name)
    db.add(material)
    db.flush()
    sample = Sample(
        workspace_id=workspace.id, material_id=material.id, seq_no=1, record_name=f"{name}_S1"
    )
    db.add(sample)
    db.flush()
    for index, (options, modulus) in enumerate(made, start=1):
        specimen = Specimen(
            workspace_id=workspace.id,
            sample_id=sample.id,
            seq_no=index,
            orientation="MD",
            record_name=f"{name}_MD_{index:02d}",
        )
        db.add(specimen)
        db.flush()
        run = TestRun(
            workspace_id=workspace.id,
            specimen_id=specimen.id,
            test_type_id=tensile.id,
            seq_no=1,
            record_name=f"{name}_MD_{index:02d}__TEN_01",
            conditions={"temperature": 296.15},
        )
        db.add(run)
        db.flush()
        result = ProcessingResult(
            test_run_id=run.id,
            source_curve_key="raw",
            storage_path="test/none.parquet",
            row_count=0,
            sha256="0" * 64,
            byte_size=0,
            steps_snapshot=[{"plugin": "tensile.elastic_modulus", "options": options}],
            scalars=[
                {"key": "youngs_modulus", "value": modulus},
                {"key": "proof_stress", "value": 300e6},
            ],
            # 실제로는 참조가 숫자로 풀린 채 남는다 — 판정은 `steps_snapshot` 만 본다.
            stages=[
                {
                    "plugin": "tensile.elastic_modulus",
                    "options": {**options, "manual_modulus": modulus}
                    if options.get("method") == "manual"
                    else options,
                }
            ],
        )
        db.add(result)
        db.flush()
        run.adopted_result_id = result.id
    db.commit()
    return material


def _link_modulus_item(db: Session) -> None:
    """선언 항목 「탄성계수」 를 문헌 키에 같은 물성으로 — 그래야 선언 줄이 지도에 선다."""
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
    db.add(PropertyLink(property_key=E_KEY, term_id=term.id, kind="same_as"))
    db.commit()


def test_재료에_적은_E_를_넣은_결과는_시험_줄이_아니라_선언_줄로_선다(
    client: TestClient, db: Session, admin_headers: dict[str, str], workspace: Workspace
) -> None:
    """2026-12-17: 18점 곡선이라 E 를 「직접 입력」 의 `@declared_youngs_modulus` 로 돌린
    결과 셋이 그 선언값을 「시험 · 등급 1」 로 세웠다 — 승인으로도 못 오르는 실측 자리다.
    같은 값은 이미 선언 줄이 제 등급(규격 2)으로 든다."""
    _link_modulus_item(db)
    material = _e_runs(db, workspace, name="MAP_E_DECL", made=[(DECLARED, 206e9)] * 3)
    material.declared_properties = [
        {
            "item": "탄성계수",
            "source": "standard",
            "reference": "EN 1993-1-2 표 3.1",
            "points": [{"value_si": 206e9, "temperature_k": 296.15}],
        }
    ]
    db.commit()

    body = _fetch(client, admin_headers, material.id)
    rows = {one["key"]: one for one in body["properties"]}
    (only,) = rows[E_KEY]["entries"]
    assert only["origin"] == "internal" and only["tier"] == 2
    # 항복은 곡선에서 잰 값 그대로 — 셈은 그 한 줄이다.
    assert body["counts"]["measured"] == 1 and body["counts"]["internal"] == 1


def test_숫자로_넣은_E_는_입력_등급_4_로_서고_잰_값과_섞이지_않는다(
    client: TestClient, db: Session, admin_headers: dict[str, str], workspace: Workspace
) -> None:
    typed = {"method": "manual", "manual_modulus": 200e9}
    material = _e_runs(
        db,
        workspace,
        name="MAP_E_TYPED",
        made=[
            ({"method": "linear_regression"}, 190e9),
            (typed, 200e9),
            (typed, 200e9),
            (typed, 200e9),
            # 재료에 적은 값을 넣었는데 그 선언을 지웠다 — 넣은 숫자만 남는다(카드와 같다).
            (DECLARED, 210e9),
        ],
    )

    body = _fetch(client, admin_headers, material.id)
    lines = {
        (one["origin"], one["method"]): one
        for one in {one["key"]: one for one in body["properties"]}[E_KEY]["entries"]
    }
    measured = lines[("measured", "youngs_modulus")]
    assert measured["count"] == 1 and measured["value_si"] == pytest.approx(190e9)
    entered = lines[("entered", "youngs_modulus · 처리에서 직접 넣은 값")]
    # **같은 숫자를 셋 넣었다고 실측이 되지 않는다** — 표본 수와 상관없이 등급 4.
    assert entered["count"] == 3 and entered["tier"] == 4
    assert entered["value_si"] == pytest.approx(200e9) and entered["ref_kind"] == "test_run"
    orphan = lines[
        ("entered", "youngs_modulus · 처리에서 재료에 적은 값을 넣음(그 선언은 지금 없음)")
    ]
    assert orphan["tier"] == 4 and orphan["value_si"] == pytest.approx(210e9)
    assert len(lines) == 3
    # 잰 값은 E 한 줄 · 항복 한 줄 — 넣은 값은 세지 않는다.
    assert body["counts"]["measured"] == 2


# --- 값 검색도 같은 판정 ---------------------------------------------------------------------


def _e_search(
    client: TestClient, db: Session, headers: dict[str, str], **params: Any
) -> dict[tuple[str, str], dict[str, Any]]:
    """「탄성계수 150~250 GPa」 — (재료, 세계) 로 편 줄."""
    if db.scalar(select(CatalogDefinition).where(CatalogDefinition.key == E_KEY)) is None:
        db.add(
            CatalogDefinition(
                key=E_KEY,
                domain="mechanical",
                name="탄성계수",
                si_unit="Pa",
                value_type="number",
            )
        )
        db.commit()
    got = client.get(
        "/api/catalog/properties/search",
        params={"q": E_KEY, "unit": "GPa", "min": 150, "max": 250, **params},
        headers=headers,
    )
    assert got.status_code == 200, got.text
    lines: dict[tuple[str, str], dict[str, Any]] = {}
    for one in got.json()["hits"]:
        assert (one["material_name"], one["world"]) not in lines, "같은 세계에 두 줄"
        lines[(one["material_name"], one["world"])] = one
    return lines


def test_값_검색의_사내_실측에_숫자로_넣은_E_가_걸리지_않는다(
    client: TestClient, db: Session, admin_headers: dict[str, str], workspace: Workspace
) -> None:
    """2026-12-17: 같은 판정이 값 검색에는 없어, 직접 친 205 GPa 셋이 「사내 실측만」 에
    등급 1(표본 3)로 걸렸다 — 방법 칸에 `method=manual` 이 적혀 있었을 뿐이다."""
    typed = {"method": "manual", "manual_modulus": 200e9}
    _e_runs(
        db,
        workspace,
        name="SEARCH_E_TYPED",
        made=[
            ({"method": "linear_regression"}, 190e9),
            (typed, 200e9),
            (typed, 200e9),
            (typed, 200e9),
        ],
    )

    only_measured = _e_search(client, db, admin_headers, origins="measured")
    (hit,) = only_measured.values()
    assert hit["world"] == "measured" and hit["value"] == pytest.approx(190)
    assert hit["count"] == 1 and hit["quality_tier"] == 2
    # 방법 칸은 **그 결과에서 돈 계산**이다 — 같은 키를 내는 DMA 선형점탄성이 먼저 등록돼
    # 있어, 전에는 인장으로 잰 E 에도 그 이름이 적혔다.
    assert hit["method"] == "탄성계수 · method=linear_regression"

    every = _e_search(client, db, admin_headers)
    entered = every[("SEARCH_E_TYPED", "entered")]
    assert entered["count"] == 3 and entered["quality_tier"] == 4
    assert entered["value"] == pytest.approx(200)
    assert entered["method"] == "탄성계수 · 처리에서 직접 넣은 값"
    assert every[("SEARCH_E_TYPED", "measured")]["value"] == pytest.approx(190)
    assert len(every) == 2

    # 「믿을 만한 것만」 에도 안 남는다 — 전에는 표본 셋이라 등급 1 이었다.
    assert set(_e_search(client, db, admin_headers, min_tier=2)) == {
        ("SEARCH_E_TYPED", "measured")
    }
    assert set(_e_search(client, db, admin_headers, origins="entered")) == {
        ("SEARCH_E_TYPED", "entered")
    }


def test_값_검색은_재료에_적은_E_를_넣은_결과를_선언_줄_하나로_낸다(
    client: TestClient, db: Session, admin_headers: dict[str, str], workspace: Workspace
) -> None:
    _link_modulus_item(db)
    material = _e_runs(db, workspace, name="SEARCH_E_DECL", made=[(DECLARED, 206e9)] * 3)
    material.declared_properties = [
        {
            "item": "탄성계수",
            "source": "standard",
            "reference": "EN 1993-1-2 표 3.1",
            "points": [{"value_si": 206e9, "temperature_k": 296.15}],
        }
    ]
    db.commit()

    (only,) = _e_search(client, db, admin_headers).values()
    assert only["world"] == "internal" and only["quality_tier"] == 2
    assert _e_search(client, db, admin_headers, origins="measured") == {}
    # 선언을 안 보는 검색에서는 사본이 유일한 흔적이다 — 지우지 않고 입력으로 낸다.
    (copy,) = _e_search(client, db, admin_headers, origins="entered").values()
    assert (
        copy["quality_tier"] == 4
        and copy["method"] == "탄성계수 · 처리에서 재료에 적은 값을 넣음"
    )
