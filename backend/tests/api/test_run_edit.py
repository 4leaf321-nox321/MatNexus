"""시험 등록 뒤 고치기 — 메타·조건 편집과 원본 교체 (VOC 2026-09-13).

등록한 뒤 지그를 적거나 시험자를 바꾸거나 파일을 잘못 올린 것을 갈 자리가 없었다.
여기서 못 박는 것 셋: **안 보낸 칸은 그대로**, 단위 딸린 조건은 **단위와 함께 SI 로**,
원본을 바꾸면 **옛 파일은 남고 옛 결과는 「옛 원본의 것」 으로 보인다.**
"""

from __future__ import annotations

import dataclasses
import hashlib
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.tests import services as test_services
from app.modules.tests.definitions import ensure_builtin_test_types
from app.modules.tests.models import Curve, TestRun
from matcore.parsers import Channel

TRA = Path(__file__).resolve().parents[1] / "fixtures" / "Example.tra"

STEPS: list[dict[str, Any]] = [
    {"plugin": "tensile.engineering", "options": {"gauge_length": 0.05, "area": 12.12e-6}},
    {"plugin": "curve.sort_unique", "options": {"x": "strain_engineering"}},
    {"plugin": "tensile.strength", "options": {}},
]


@pytest.fixture
def run(client: TestClient, db: Session, admin_headers: dict[str, str]) -> dict[str, Any]:
    ensure_builtin_test_types(db)
    db.commit()
    material = client.post(
        "/api/materials",
        json={"family": "Metal", "category": "Steel", "grade": "SECC", "spec_thickness": 1.0},
        headers=admin_headers,
    ).json()
    sample = client.post(
        f"/api/materials/{material['id']}/samples", json={}, headers=admin_headers
    ).json()
    specimen = client.post(
        f"/api/samples/{sample['id']}/specimens",
        json={"orientation": "MD"},
        headers=admin_headers,
    ).json()
    created = client.post(
        "/api/test-runs",
        data={
            "specimen_id": specimen["id"],
            "test_type": "tensile",
            "conditions": '{"temperature": 25, "speed_elastic": 10}',
            "condition_units": '{"temperature": "degC", "speed_elastic": "mm/min"}',
            "operator": "김시험",
            "note": "처음 메모",
        },
        files={"file": ("Example.tra", TRA.read_bytes())},
        headers=admin_headers,
    )
    assert created.status_code == 202, created.text
    body: dict[str, Any] = created.json()
    return body


class TestUpdate:
    def test_보낸_칸만_바뀌고_조건은_단위와_함께_SI_로_담긴다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        run: dict[str, Any],
    ) -> None:
        patched = client.patch(
            f"/api/test-runs/{run['id']}",
            json={
                "operator": "박시험",
                "instrument": "Zwick Z100",
                # 온도는 그대로, 속도만 바꾼다 — 화면은 조건 전부를 보낸다.
                "conditions": {"temperature": 25, "speed_elastic": 5, "testing_group": "A조"},
                "condition_units": {"temperature": "degC", "speed_elastic": "mm/min"},
            },
            headers=admin_headers,
        )
        assert patched.status_code == 200, patched.text
        body = patched.json()
        assert body["operator"] == "박시험"
        assert body["instrument"] == "Zwick Z100"
        assert body["note"] == "처음 메모", "안 보낸 칸은 그대로다"

        stored = db.get(TestRun, uuid.UUID(run["id"]))
        assert stored is not None
        db.refresh(stored)
        assert stored.conditions["speed_elastic"] == pytest.approx(5 / 60000)
        assert stored.conditions["temperature"] == pytest.approx(298.15)
        assert stored.conditions["testing_group"] == "A조"
        assert stored.input_units["speed_elastic"] == "mm/min"
        assert stored.instrument_term_id is not None, "장비는 기준정보를 거친다"

    def test_조건을_비우면_그_조건이_빠진다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        run: dict[str, Any],
    ) -> None:
        patched = client.patch(
            f"/api/test-runs/{run['id']}",
            json={
                "conditions": {"temperature": 25},
                "condition_units": {"temperature": "degC"},
            },
            headers=admin_headers,
        )
        assert patched.status_code == 200, patched.text
        stored = db.get(TestRun, uuid.UUID(run["id"]))
        assert stored is not None
        db.refresh(stored)
        assert "speed_elastic" not in stored.conditions
        assert "speed_elastic" not in stored.input_units

    def test_정의에_없는_조건과_틀린_단위는_거절한다(
        self, client: TestClient, admin_headers: dict[str, str], run: dict[str, Any]
    ) -> None:
        unknown = client.patch(
            f"/api/test-runs/{run['id']}",
            json={"conditions": {"nope": 1}},
            headers=admin_headers,
        )
        assert unknown.status_code == 422
        wrong_unit = client.patch(
            f"/api/test-runs/{run['id']}",
            json={
                "conditions": {"speed_elastic": 10},
                "condition_units": {"speed_elastic": "K"},
            },
            headers=admin_headers,
        )
        assert wrong_unit.status_code == 422

    def test_바뀐_것이_없으면_감사_기록도_없다(
        self, client: TestClient, admin_headers: dict[str, str], run: dict[str, Any]
    ) -> None:
        before = client.get("/api/audit", headers=admin_headers)
        assert before.status_code == 200
        count = len(before.json()["items"]) if "items" in before.json() else len(before.json())
        same = client.patch(
            f"/api/test-runs/{run['id']}", json={"operator": "김시험"}, headers=admin_headers
        )
        assert same.status_code == 200
        after = client.get("/api/audit", headers=admin_headers).json()
        assert (len(after["items"]) if "items" in after else len(after)) == count


class TestReplaceSource:
    def test_같은_이름으로_바꿔도_옛_원본은_그대로다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        run: dict[str, Any],
    ) -> None:
        """고친 파일은 대개 **같은 이름**이다(2026-10-04). 같은 폴더에 두면 옛 원본이
        덮였다."""
        from app.shared import filestore

        for extra in (b"\r\n", b"\r\n\r\n"):
            replaced = client.post(
                f"/api/test-runs/{run['id']}/source",
                files={"file": ("Example.tra", TRA.read_bytes() + extra)},
                headers=admin_headers,
            )
            assert replaced.status_code == 202, replaced.text
        stored = db.get(TestRun, uuid.UUID(run["id"]))
        assert stored is not None
        db.refresh(stored)
        paths = [one["path"] for one in stored.source_history] + [stored.source_path]
        assert len(set(paths)) == 3, paths
        # 처음 원본이 내용 그대로 남아 있다 — 이력의 해시와 맞는다.
        assert filestore.read_bytes(stored.source_history[0]["path"]) == TRA.read_bytes()
        assert stored.source_path is not None
        assert filestore.read_bytes(stored.source_path) == TRA.read_bytes() + b"\r\n\r\n"

        # 배포 뒤 점검 스크립트 — 지금은 덮인 것이 없고, 이력의 해시와 내용이 어긋나면 잡는다.
        from sqlalchemy.orm.attributes import flag_modified
        from test_check_fixes_script import check_script

        script = check_script()
        assert script.overwritten_sources(db) == []
        stored.source_history[0]["sha256"] = "0" * 64
        flag_modified(stored, "source_history")
        db.commit()
        assert len(script.overwritten_sources(db)) == 1

    def test_원본을_바꾸면_옛_파일이_남고_옛_결과는_옛_원본의_것으로_보인다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        run: dict[str, Any],
    ) -> None:
        run_id = uuid.UUID(run["id"])
        assert test_services.parse_run(db, run_id) == "parsed"
        result = client.post(
            "/api/processing/results",
            json={"test_run_id": run["id"], "steps": STEPS},
            headers=admin_headers,
        )
        assert result.status_code == 201, result.text
        adopted = client.post(
            f"/api/processing/results/{result.json()['id']}/adopt", headers=admin_headers
        )
        assert adopted.status_code == 200 and adopted.json()["stale"] is False

        # 같은 내용에 줄 하나를 더한 파일 — 다른 sha 가 나온다.
        replaced = client.post(
            f"/api/test-runs/{run['id']}/source",
            files={"file": ("Example_v2.tra", TRA.read_bytes() + b"\r\n")},
            headers=admin_headers,
        )
        assert replaced.status_code == 202, replaced.text
        body = replaced.json()
        assert body["previous_filename"] == "Example.tra"
        assert body["stale_results"] == 1
        assert "다시 돌리세요" in body["message"]

        stored = db.get(TestRun, run_id)
        assert stored is not None
        db.refresh(stored)
        assert stored.source_filename == "Example_v2.tra"
        assert stored.source_replaced_at is not None
        assert stored.status == "uploaded", "다시 읽기가 큐에 들어갔다"
        assert len(stored.source_history) == 1
        assert stored.source_history[0]["filename"] == "Example.tra"
        assert stored.source_history[0]["sha256"] == run["source_sha256"]
        assert stored.source_sha256 != run["source_sha256"]
        # 옛 파일은 지우지 않는다.
        from app.shared import filestore

        assert filestore.read_bytes(stored.source_history[0]["path"]) == TRA.read_bytes()

        # 옛 결과는 그대로 있고, 「옛 원본의 것」 으로 보인다. 채택도 풀지 않는다.
        listed = client.get(
            "/api/processing/results", params={"test_run_id": run["id"]}, headers=admin_headers
        ).json()
        assert len(listed) == 1
        assert listed[0]["stale"] is True and listed[0]["is_adopted"] is True

        shown = client.get(f"/api/test-runs/{run['id']}", headers=admin_headers).json()
        assert shown["source_filename"] == "Example_v2.tra"
        assert shown["source_history"][0]["filename"] == "Example.tra"
        assert shown["source_replaced_at"] is not None

        # 다시 읽고 새로 돌린 결과는 옛 것이 아니다.
        assert test_services.parse_run(db, run_id) == "parsed"
        fresh = client.post(
            "/api/processing/results",
            json={"test_run_id": run["id"], "steps": STEPS},
            headers=admin_headers,
        )
        assert fresh.status_code == 201, fresh.text
        listed = client.get(
            "/api/processing/results", params={"test_run_id": run["id"]}, headers=admin_headers
        ).json()
        by_id = {one["id"]: one for one in listed}
        assert by_id[fresh.json()["id"]]["stale"] is False
        assert by_id[result.json()["id"]]["stale"] is True

    def test_다시_읽어_곡선_값이_바뀌면_옛_결과는_낡았다고_말한다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        run: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """**형식을 고쳐 다시 읽으면 원본은 그대로인데 곡선이 바뀐다**(2026-12-18).

        전에는 낡음 판정이 원본 교체만 봐서, 단위를 고친 형식으로 다시 읽어 힘이 통째로
        1000배가 돼도 그 전에 채택한 결과가 「낡음」 없이 통계 · 카드로 갔다. 같은 것을 다시
        읽은 것은 결과를 안 바꾸므로 낡지 않았다고 해야 한다 — 다시 읽기마다 낡았다고 하면
        경고가 소음이 된다.
        """
        run_id = uuid.UUID(run["id"])
        assert test_services.parse_run(db, run_id) == "parsed"
        result = client.post(
            "/api/processing/results",
            json={"test_run_id": run["id"], "steps": STEPS},
            headers=admin_headers,
        )
        assert result.status_code == 201, result.text
        adopted = client.post(
            f"/api/processing/results/{result.json()['id']}/adopt", headers=admin_headers
        )
        assert adopted.status_code == 200 and adopted.json()["stale"] is False

        def listed() -> dict[str, Any]:
            got = client.get(
                "/api/processing/results",
                params={"test_run_id": run["id"]},
                headers=admin_headers,
            ).json()
            return {one["id"]: one for one in got}

        def reparse() -> None:
            again = client.post(f"/api/test-runs/{run['id']}/reparse", headers=admin_headers)
            assert again.status_code == 202, again.text
            assert test_services.parse_run(db, run_id) == "parsed"

        # 같은 것을 다시 읽었다 — 곡선이 안 바뀌었다.
        reparse()
        assert listed()[result.json()["id"]]["stale"] is False
        stored = db.get(TestRun, run_id)
        assert stored is not None
        db.refresh(stored)
        assert stored.curves_changed_at is None

        # 형식을 고쳐 다시 읽은 셈 — 읽는 함수를 감싸 힘 채널만 바꾼다.
        original = test_services._pick_reader

        def reading(change: Callable[[Channel], Channel]) -> Callable[..., Any]:
            def fixed(*args: Any) -> Any:
                picked = original(*args)
                assert picked is not None
                how, source, notes = picked

                def read(raw: bytes) -> Any:
                    parsed = source(raw)
                    curves = tuple(
                        dataclasses.replace(
                            curve,
                            channels=tuple(
                                change(one) if one.key == "force" else one
                                for one in curve.channels
                            ),
                        )
                        for curve in parsed.all_curves
                    )
                    return dataclasses.replace(parsed, curves=curves)

                return how, read, notes

            return fixed

        def shas() -> set[str | None]:
            return set(db.scalars(select(Curve.sha256).where(Curve.test_run_id == run_id)))

        # 이름표만 고쳐 다시 읽었다 — 파일 바이트는 바뀌지만 값은 같다. 바이트가 달라야 옛
        # 파일을 읽어 값을 견주는 길을 지난다(같은 바이트는 그 앞에서 끝난다).
        before = shas()
        monkeypatch.setattr(
            test_services,
            "_pick_reader",
            reading(lambda one: dataclasses.replace(one, label="Force (다시 읽음)")),
        )
        reparse()
        assert shas() != before, "이름표가 파일에 들어 바이트가 바뀐다"
        assert listed()[result.json()["id"]]["stale"] is False
        db.refresh(stored)
        assert stored.curves_changed_at is None, "값이 같으면 바뀐 때를 안 찍는다"

        # 단위를 바로잡아 다시 읽은 셈 — N 으로 읽던 힘을 kN 으로 고쳐 1000배가 됐다.
        monkeypatch.setattr(
            test_services,
            "_pick_reader",
            reading(
                lambda one: dataclasses.replace(
                    one,
                    values=tuple(
                        None if value is None else value * 1000 for value in one.values
                    ),
                )
            ),
        )
        reparse()
        old = listed()[result.json()["id"]]
        assert old["stale"] is True, "다시 읽어 곡선 값이 바뀌었으면 옛 결과는 낡았다"
        assert old["is_adopted"] is True, "채택은 풀지 않는다"
        assert any(
            "다시 읽어 곡선 값이 바뀌었습니다" in one["message"] for one in old["warnings"]
        )
        db.refresh(stored)
        assert stored.curves_changed_at is not None
        assert stored.source_replaced_at is None, "원본은 바뀌지 않았다"

        # 다시 처리한 결과는 새 곡선의 것이다.
        fresh = client.post(
            "/api/processing/results",
            json={"test_run_id": run["id"], "steps": STEPS},
            headers=admin_headers,
        )
        assert fresh.status_code == 201, fresh.text
        assert listed()[fresh.json()["id"]]["stale"] is False

    def test_꼬리표만_바뀐_곡선은_값이_같다고_본다(self) -> None:
        """라벨 · 원래 단위만 바뀐 곡선은 처리 결과를 안 바꾼다 — 바이트는 달라도 낡지 않았다.

        값이 바뀌면 바뀐 것이고, 옛 파일을 못 읽으면 바뀐 것으로 본다(조용히 넘기면 낡은 결과가
        안 보인다).
        """
        from app.shared import filestore
        from matcore import curves
        from matcore.parsers import Channel

        values = (0.0, 1.0, 2.0)
        old = curves.to_parquet([Channel("force", "힘", "N", values, "kN")])
        stored = filestore.write_bytes(
            old, relative_dir="values-changed", filename="raw.parquet"
        )
        relabeled = curves.to_parquet([Channel("force", "Force", "N", values, "N")])
        assert relabeled != old, "바이트는 다르다"
        assert not test_services._values_changed(
            stored.sha256, stored.relative_path, relabeled
        )
        scaled = curves.to_parquet(
            [Channel("force", "힘", "N", tuple(one * 1000 for one in values), "kN")]
        )
        assert test_services._values_changed(stored.sha256, stored.relative_path, scaled)
        assert test_services._values_changed(None, "없는/곳.parquet", relabeled)

    def test_다시_읽다_저장이_막혀도_옛_곡선_파일이_남는다(
        self,
        client: TestClient,
        db: Session,
        admin_headers: dict[str, str],
        run: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """**옛 곡선 파일은 커밋이 끝나야 지운다**(2026-12-22, 기능 점검 A2).

        전에는 곡선을 같은 이름으로 커밋 전에 덮어써서, 그 뒤 저장이 막히면 행은 옛 곡선(옛
        sha · 행 수)으로 되돌아가는데 파일은 새 내용이었다 — 옛 곡선은 어디에도 없었다.
        """
        from app.shared import filestore

        run_id = uuid.UUID(run["id"])
        assert test_services.parse_run(db, run_id) == "parsed"

        def rows() -> dict[str, tuple[str | None, str]]:
            db.expire_all()
            return {
                one.key: (one.sha256, one.storage_path)
                for one in db.scalars(select(Curve).where(Curve.test_run_id == run_id))
            }

        def on_disk() -> set[str]:
            stored = db.get(TestRun, run_id)
            assert stored is not None
            folder = f"{filestore.run_dir(run_id, stored.created_at)}/curves"
            return {f"{folder}/{one.name}" for one in filestore.resolve(folder).iterdir()}

        def intact(found: dict[str, tuple[str | None, str]]) -> None:
            for sha, path in found.values():
                assert hashlib.sha256(filestore.read_bytes(path)).hexdigest() == sha

        before = rows()
        assert before
        intact(before)

        # 단위를 고쳐 다시 읽은 셈(힘 1000배) — 곡선을 쓴 **뒤의** 저장이 막힌다.
        original = test_services._pick_reader

        def scaled(*args: Any) -> Any:
            picked = original(*args)
            assert picked is not None
            how, source, notes = picked

            def read(raw: bytes) -> Any:
                parsed = source(raw)
                curves = tuple(
                    dataclasses.replace(
                        curve,
                        channels=tuple(
                            dataclasses.replace(
                                one,
                                values=tuple(
                                    None if value is None else value * 1000
                                    for value in one.values
                                ),
                            )
                            if one.key == "force"
                            else one
                            for one in curve.channels
                        ),
                    )
                    for curve in parsed.all_curves
                )
                return dataclasses.replace(parsed, curves=curves)

            return how, read, notes

        def reparse() -> str:
            again = client.post(f"/api/test-runs/{run['id']}/reparse", headers=admin_headers)
            assert again.status_code == 202, again.text
            return test_services.parse_run(db, run_id)

        def blocked(*_args: Any) -> None:
            raise RuntimeError("저장 중 막힘")

        summary = test_services._store_summary
        monkeypatch.setattr(test_services, "_pick_reader", scaled)
        monkeypatch.setattr(test_services, "_store_summary", blocked)
        assert reparse() == "failed"
        assert rows() == before, "행은 옛 곡선 그대로"
        intact(before)
        assert on_disk() == {path for _, path in before.values()}, "새로 쓴 파일은 치운다"

        # 막힘이 풀려 다시 읽으면 새 곡선이 되고, 옛 파일은 커밋한 뒤에 지운다.
        monkeypatch.setattr(test_services, "_store_summary", summary)
        assert reparse() == "parsed"
        after = rows()
        assert {sha for sha, _ in after.values()} != {sha for sha, _ in before.values()}
        intact(after)
        assert on_disk() == {path for _, path in after.values()}, "옛 파일은 남기지 않는다"
