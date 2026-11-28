"""封孔交接回执领域测试。

覆盖题述的完整业务场景：
1. 新建孔先尝试直接封孔（跳过开始钻进/确认终孔必须拒绝，状态不变）；
2. 正常钻进及终孔，终孔锁定末轮日志；
3. 封孔受理校验工程/孔号一致、末轮证据已审阅且未撤销；
4. 补正申请（末轮更正）与迟到的末轮审阅交错提交，回执不产生冲突；
5. 现场两人并发操作同一笔合法封孔，只允许一次封孔生效；
6. 接班班组按回执查询在途/办结状态、待补情况和可执行动作；
7. 已封孔记录可追溯符合终孔条件且未撤销的末轮证据。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.main import app
from app.sealing import sealing_registry
from app.store import store

client = TestClient(app)


def _create_borehole(no: str = "ZK-T-SEAL", project: str = "PROJ-0001") -> dict:
    response = client.post("/api/borehole_record", json={
        "values": {
            "钻孔编号": no,
            "所属项目": project,
            "钻孔深度(m)": "20.0",
        }
    })
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    return data["entry"]


def _create_log(borehole_no: str, round_no: str = "第1回次", depth: str = "0-20.0") -> dict:
    response = client.post("/api/drilling_log", json={
        "values": {
            "钻孔编号": borehole_no,
            "钻进回次": round_no,
            "进尺深度(m)": depth,
        }
    })
    data = response.json()
    assert data["ok"] is True
    return data["entry"]


def _action(module: str, entry_id: int, action: str, values: dict | None = None) -> dict:
    payload: dict = {"action": action}
    if values is not None:
        payload["values"] = values
    return client.post(f"/api/{module}/{entry_id}/actions", json=payload).json()


class TestSealingOrderGuard:
    """封孔顺序：跳过开始钻进或确认终孔必须拒绝且状态不变。"""

    def test_new_borehole_cannot_be_sealed_directly(self):
        borehole = _create_borehole("ZK-T-GUARD")
        assert borehole["status"] == "待开孔"

        # 待开孔直接执行封孔：拒绝，且列表不能出现已封孔
        result = _action("borehole_record", borehole["id"], "执行封孔")
        assert result["ok"] is False
        assert "未受理封孔交接回执" in result["message"]

        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "待开孔"

        # 待开孔直接申请封孔同样拒绝
        result = _action("borehole_record", borehole["id"], "申请封孔")
        assert result["ok"] is False
        assert "状态保持不变" in result["message"]
        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "待开孔"

    def test_drilling_borehole_cannot_skip_terminal_hole(self):
        borehole = _create_borehole("ZK-T-GUARD2")
        _action("borehole_record", borehole["id"], "开始钻进")

        for action in ("申请封孔", "执行封孔"):
            result = _action("borehole_record", borehole["id"], action)
            assert result["ok"] is False
            detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
            assert detail["status"] == "钻进中"

    def test_start_drilling_only_from_pending(self):
        borehole = _create_borehole("ZK-T-GUARD3")
        _action("borehole_record", borehole["id"], "开始钻进")
        # 重复开始钻进拒绝
        result = _action("borehole_record", borehole["id"], "开始钻进")
        assert result["ok"] is False
        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "钻进中"

    def test_terminal_hole_requires_drilling_log(self):
        borehole = _create_borehole("ZK-T-NOLOG")
        _action("borehole_record", borehole["id"], "开始钻进")
        result = _action("borehole_record", borehole["id"], "确认终孔")
        assert result["ok"] is False
        assert "末轮记录缺失" in result["message"]
        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "钻进中"


class TestSealingHandoffFlow:
    """正常钻进、终孔、封孔交接全流程。"""

    def _prepare_terminal_borehole(self, no: str = "ZK-T-FLOW") -> tuple[dict, dict]:
        borehole = _create_borehole(no)
        log = _create_log(no)
        _action("borehole_record", borehole["id"], "开始钻进")
        # 日志填写并审阅
        _action("drilling_log", log["id"], "提交日志")
        reviewed = _action("drilling_log", log["id"], "审阅通过")
        assert reviewed["ok"] is True
        result = _action("borehole_record", borehole["id"], "确认终孔")
        assert result["ok"] is True
        final_log = client.get(f"/api/drilling_log/{log['id']}").json()
        assert final_log["末轮"] is True
        return client.get(f"/api/borehole_record/{borehole['id']}").json(), final_log

    def test_apply_rejects_unreviewed_final_log(self):
        borehole = _create_borehole("ZK-T-UNREVIEWED")
        log = _create_log(borehole["钻孔编号"])
        _action("borehole_record", borehole["id"], "开始钻进")
        _action("drilling_log", log["id"], "提交日志")
        _action("borehole_record", borehole["id"], "确认终孔")

        result = _action("borehole_record", borehole["id"], "申请封孔")
        assert result["ok"] is False
        assert "须审阅通过" in result["message"]
        assert sealing_registry.get_for_borehole(borehole["id"]) is None

    def test_apply_rejects_mismatched_log(self):
        borehole, final_log = self._prepare_terminal_borehole("ZK-T-MATCH")
        other = _create_log("ZK-T-MATCH-OTHER", round_no="第9回次")
        other["末轮"] = True
        # 指定其他孔号的日志：工程/孔号不一致，拒绝
        result = _action(
            "borehole_record", borehole["id"], "申请封孔",
            {"末轮日志id": other["id"]},
        )
        assert result["ok"] is False
        assert "孔号" in result["message"]

    def test_apply_and_seal_happy_path(self):
        borehole, final_log = self._prepare_terminal_borehole("ZK-T-HAPPY")

        applied = _action("borehole_record", borehole["id"], "申请封孔")
        assert applied["ok"] is True
        receipt = applied["receipt"]
        assert receipt is not None
        assert receipt["回执状态"] == "在途"
        assert receipt["待补"] is False
        assert receipt["末轮证据日志"] == final_log["id"]
        assert "执行封孔" in receipt["接班可执行动作"]

        sealed = _action("borehole_record", borehole["id"], "执行封孔")
        assert sealed["ok"] is True
        assert sealed["entry"]["status"] == "已封孔"
        assert sealed["receipt"]["回执状态"] == "已办结"
        assert sealed["receipt"]["接班可执行动作"] == ["查询回执"]

        # 列表中确实显示已封孔，且可经回执追溯未撤销的末轮证据
        listing = client.get(
            "/api/borehole_record", params={"钻孔编号": "ZK-T-HAPPY"}
        ).json()
        assert listing["items"][0]["status"] == "已封孔"

        receipt_detail = client.get(
            f"/api/sealing-receipts/{sealed['receipt']['id']}"
        ).json()
        snapshot = receipt_detail["末轮证据快照"]
        assert snapshot["log_id"] == final_log["id"]
        assert snapshot["末轮"] is True
        assert snapshot["已撤销"] is False
        assert snapshot["status"] == "已审阅"

    def test_duplicate_apply_returns_same_receipt(self):
        borehole, _ = self._prepare_terminal_borehole("ZK-T-IDEMPOTENT")
        first = _action("borehole_record", borehole["id"], "申请封孔")
        second = _action("borehole_record", borehole["id"], "申请封孔")
        assert second["ok"] is True
        assert second["receipt"]["id"] == first["receipt"]["id"]
        assert "已在途" in second["message"]

    def test_reapply_after_finished_rejected(self):
        borehole, _ = self._prepare_terminal_borehole("ZK-T-REAPPLY")
        _action("borehole_record", borehole["id"], "申请封孔")
        sealed = _action("borehole_record", borehole["id"], "执行封孔")
        assert sealed["entry"]["status"] == "已封孔"
        again = _action("borehole_record", borehole["id"], "申请封孔")
        assert again["ok"] is False
        assert "已封孔" in again["message"]
        # 回执仍只有一张且已办结
        receipts = client.get(
            "/api/sealing-receipts", params={"borehole_no": "ZK-T-REAPPLY"}
        ).json()
        assert receipts["total"] == 1
        assert receipts["items"][0]["回执状态"] == "已办结"

    def test_seal_without_apply_rejected_and_status_unchanged(self):
        borehole, _ = self._prepare_terminal_borehole("ZK-T-NOAPPLY")
        result = _action("borehole_record", borehole["id"], "执行封孔")
        assert result["ok"] is False
        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "已终孔"


class TestCorrectionInterleaving:
    """补正申请与迟到末轮审阅交错：回执不产生互相冲突的结论。"""

    def _sealing_in_transit(self, no: str) -> tuple[dict, dict, dict]:
        borehole = _create_borehole(no)
        log = _create_log(no)
        _action("borehole_record", borehole["id"], "开始钻进")
        _action("drilling_log", log["id"], "提交日志")
        _action("drilling_log", log["id"], "审阅通过")
        _action("borehole_record", borehole["id"], "确认终孔")
        applied = _action("borehole_record", borehole["id"], "申请封孔")
        assert applied["ok"] is True
        borehole = client.get(f"/api/borehole_record/{borehole['id']}").json()
        return borehole, client.get(f"/api/drilling_log/{log['id']}").json(), applied["receipt"]

    def test_correction_requires_receipt_and_reason(self):
        borehole = _create_borehole("ZK-T-CORR-GUARD")
        log = _create_log(borehole["钻孔编号"])
        # 普通（非末轮）日志不能走末轮更正入口
        result = _action("drilling_log", log["id"], "末轮更正", {"更正资料": "补岩芯描述"})
        assert result["ok"] is False
        assert "末轮" in result["message"]

    def test_final_log_without_receipt_cannot_correct(self):
        # 已终孔、末轮已锁定但尚未申请封孔：没有回执，末轮更正同样拒绝
        borehole = _create_borehole("ZK-T-CORR-NORECEIPT")
        log = _create_log(borehole["钻孔编号"])
        _action("borehole_record", borehole["id"], "开始钻进")
        _action("drilling_log", log["id"], "提交日志")
        _action("drilling_log", log["id"], "审阅通过")
        _action("borehole_record", borehole["id"], "确认终孔")
        final_log = client.get(f"/api/drilling_log/{log['id']}").json()
        assert final_log["末轮"] is True

        result = _action(
            "drilling_log", log["id"], "末轮更正", {"更正资料": "补岩芯描述"}
        )
        assert result["ok"] is False
        assert "封孔交接回执" in result["message"]

    def test_interleaved_correction_and_late_review(self):
        borehole, old_log, receipt = self._sealing_in_transit("ZK-T-INTERLEAVE")

        # 值班人收到一张更正资料：末轮更正入口关联回执
        correction = _action(
            "drilling_log", old_log["id"], "末轮更正",
            {"更正资料": "末轮回次岩芯采取率更正为60%"},
        )
        assert correction["ok"] is True
        new_log = correction["entry"]
        assert new_log["末轮"] is True
        assert new_log["已撤销"] is False
        assert new_log["末轮版本"] == old_log["末轮版本"] + 1
        assert new_log["关联回执"] == receipt["id"]

        # 旧证据已撤销，钻孔状态仍是已终孔（未被错误办结成已封孔）
        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "已终孔"

        receipt_view = correction["receipt"]
        assert receipt_view["待补"] is True
        assert "执行封孔" not in receipt_view["接班可执行动作"]
        assert receipt_view["更正次数"] == 1

        # 待补期间执行封孔拒绝
        blocked = _action("borehole_record", borehole["id"], "执行封孔")
        assert blocked["ok"] is False
        assert "待补" in blocked["message"]
        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "已终孔"

        # 迟到的旧版本审阅回单：旧日志已撤销，必须拒绝，不能覆盖待补
        late = _action("drilling_log", old_log["id"], "审阅通过")
        assert late["ok"] is False
        assert "撤销" in late["message"]
        receipt_after_late = client.get(
            f"/api/sealing-receipts/{receipt['id']}"
        ).json()
        assert receipt_after_late["待补"] is True

        # 新末轮日志走填写、审阅；审阅通过后回执解除待补
        _action("drilling_log", new_log["id"], "提交日志")
        reviewed = _action("drilling_log", new_log["id"], "审阅通过")
        assert reviewed["ok"] is True
        assert reviewed["receipt"]["待补"] is False
        assert "执行封孔" in reviewed["receipt"]["接班可执行动作"]

        # 接班班组据此完成封孔，只生效一次
        sealed = _action("borehole_record", borehole["id"], "执行封孔")
        assert sealed["ok"] is True
        assert sealed["entry"]["status"] == "已封孔"

        final_receipt = client.get(
            f"/api/sealing-receipts/{receipt['id']}"
        ).json()
        assert final_receipt["回执状态"] == "已办结"
        assert final_receipt["末轮证据日志"] == new_log["id"]
        snapshot = final_receipt["末轮证据快照"]
        assert snapshot["已撤销"] is False
        assert final_receipt["更正历史"][0]["old_log_id"] == old_log["id"]
        assert final_receipt["更正历史"][0]["new_log_id"] == new_log["id"]

        # 已办结后再发起末轮更正只允许查询，不允许更正
        after = _action(
            "drilling_log", new_log["id"], "末轮更正",
            {"更正资料": "再次更正"},
        )
        assert after["ok"] is False
        assert "已办结" in after["message"]

    def test_correction_without_material_rejected(self):
        borehole, old_log, receipt = self._sealing_in_transit("ZK-T-NOREASON")
        result = _action("drilling_log", old_log["id"], "末轮更正", {})
        assert result["ok"] is False
        assert "更正资料" in result["message"]
        # 状态未变
        untouched = client.get(f"/api/drilling_log/{old_log['id']}").json()
        assert untouched["已撤销"] is False


class TestConcurrentSealing:
    """两人并发操作同一笔合法封孔：只允许一次封孔生效。"""

    def test_concurrent_execute_sealing_only_one_takes_effect(self):
        borehole = _create_borehole("ZK-T-CONCURRENT")
        log = _create_log(borehole["钻孔编号"])
        _action("borehole_record", borehole["id"], "开始钻进")
        _action("drilling_log", log["id"], "提交日志")
        _action("drilling_log", log["id"], "审阅通过")
        _action("borehole_record", borehole["id"], "确认终孔")
        _action("borehole_record", borehole["id"], "申请封孔")

        def seal() -> dict:
            return _action("borehole_record", borehole["id"], "执行封孔")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: seal(), range(2)))

        # 只有一次封孔生效；另一次被识别为重复执行，返回失败但附已办结回执
        success = [r for r in results if r["ok"]]
        rejected = [r for r in results if not r["ok"]]
        assert len(success) == 1
        assert len(rejected) == 1
        assert "不再生效" in rejected[0]["message"]
        assert all(
            r["receipt"] is not None and r["receipt"]["回执状态"] == "已办结"
            for r in results
        )

        detail = client.get(f"/api/borehole_record/{borehole['id']}").json()
        assert detail["status"] == "已封孔"
        # 同一钻孔只有一张回执
        receipts = client.get(
            "/api/sealing-receipts", params={"borehole_no": "ZK-T-CONCURRENT"}
        ).json()
        assert receipts["total"] == 1

    def test_concurrent_apply_only_one_receipt(self):
        borehole = _create_borehole("ZK-T-CONCURRENT-APPLY")
        log = _create_log(borehole["钻孔编号"])
        _action("borehole_record", borehole["id"], "开始钻进")
        _action("drilling_log", log["id"], "提交日志")
        _action("drilling_log", log["id"], "审阅通过")
        _action("borehole_record", borehole["id"], "确认终孔")

        def apply() -> dict:
            return _action("borehole_record", borehole["id"], "申请封孔")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: apply(), range(2)))

        assert all(r["ok"] for r in results)
        receipt_ids = {r["receipt"]["id"] for r in results}
        assert len(receipt_ids) == 1


class TestLegacySealedEvidence:
    """历史已封孔记录须能追溯符合终孔条件且未撤销的末轮证据。"""

    def test_seed_sealed_borehole_has_finished_receipt(self):
        sealed_rows = [
            row for row in store.rows("borehole_record") if row.get("status") == "已封孔"
        ]
        assert sealed_rows
        for borehole in sealed_rows:
            receipt = sealing_registry.get_for_borehole(borehole["id"])
            assert receipt is not None
            assert receipt["status"] == "已办结"
            snapshot = receipt["evidence_snapshot"]
            assert snapshot["末轮"] is True
            assert snapshot["已撤销"] is False
            assert snapshot["status"] == "已审阅"
            assert snapshot["钻孔编号"] == borehole["钻孔编号"]

    def test_receipt_list_endpoint_filters(self):
        response = client.get("/api/sealing-receipts", params={"status": "已办结"})
        assert response.status_code == 200
        data = response.json()
        assert data["total"] >= 1
        assert all(item["回执状态"] == "已办结" for item in data["items"])

        response = client.get("/api/sealing-receipts", params={"status": "在途"})
        assert response.status_code == 200
        assert isinstance(response.json()["items"], list)

    def test_unknown_receipt_404(self):
        response = client.get("/api/sealing-receipts/FH-9999")
        assert response.status_code == 404


class TestDrillingLogStateMachine:
    """钻探日志自身状态机与撤销证据保护。"""

    def test_cannot_review_before_submit(self):
        log = _create_log("ZK-T-LOGSM")
        result = _action("drilling_log", log["id"], "审阅通过")
        assert result["ok"] is False
        detail = client.get(f"/api/drilling_log/{log['id']}").json()
        assert detail["status"] == "待填写"

    def test_new_log_carries_evidence_fields(self):
        log = _create_log("ZK-T-NEWLOG")
        assert log["末轮"] is False
        assert log["已撤销"] is False
        assert log["末轮版本"] == 1
        assert log["关联回执"] is None

    def test_logs_of_sealed_borehole_are_query_only(self):
        """封孔办结后钻探日志仅可查询，状态变更与末轮更正都拒绝。"""
        borehole = _create_borehole("ZK-T-SEALED-LOG")
        log = _create_log(borehole["钻孔编号"])
        _action("borehole_record", borehole["id"], "开始钻进")
        _action("drilling_log", log["id"], "提交日志")
        _action("drilling_log", log["id"], "审阅通过")
        _action("borehole_record", borehole["id"], "确认终孔")
        _action("borehole_record", borehole["id"], "申请封孔")
        sealed = _action("borehole_record", borehole["id"], "执行封孔")
        assert sealed["ok"] is True

        for action in ("退回补充", "末轮更正"):
            values = {"更正资料": "x"} if action == "末轮更正" else None
            result = _action("drilling_log", log["id"], action, values)
            assert result["ok"] is False
            assert "仅可查询" in result["message"]
            assert result["receipt"] is not None
            assert result["receipt"]["回执状态"] == "已办结"

        # 日志本身未被改动
        untouched = client.get(f"/api/drilling_log/{log['id']}").json()
        assert untouched["status"] == "已审阅"
        assert untouched["已撤销"] is False
