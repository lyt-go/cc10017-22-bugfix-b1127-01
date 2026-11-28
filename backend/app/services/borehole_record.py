"""钻孔记录领域服务。

钻孔状态必须沿 待开孔 → 钻进中 → 已终孔 → 已封孔 单向推进，封孔不再是一次
未经检查的状态跳转：
- 跳过开始钻进/确认终孔直接执行封孔一律拒绝，钻孔状态保持不变；
- 申请封孔须持有与申请工程、孔号一致且已审阅、未撤销的末轮钻探日志证据，
  登记一张在途封孔交接回执（同孔并发申请幂等，只受理一张）；
- 执行封孔凭在途且无待补的回执办结，回执不存在/已办结/待补都拒绝，保证现场
  两人并发操作同一笔合法封孔时只允许一次封孔生效。
"""
from __future__ import annotations

from typing import Any

from app.sealing import RECEIPT_FINISHED, sealing_registry
from app.services.base import BaseModuleService
from app.store import store


class BoreholeRecordService(BaseModuleService):
    MODULE = "borehole_record"
    ENTITY = "钻孔档案"
    LIST_FIELDS = ["钻孔编号", "所属项目", "钻孔深度(m)", "孔口标高(m)", "地下水水位(m)", "钻探日期", "钻机型号", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "所属项目", "钻孔深度(m)"]
    STATUS_ORDER = ["待开孔", "钻进中", "已终孔", "已封孔"]
    # 申请封孔单独走回执流程；执行封孔由回执驱动，均不在通用映射内直接跳转
    ACTION_RULES = {"开始钻进": "钻进中", "确认终孔": "已终孔"}
    NEGATIVE_ACTIONS = []

    def _logs_of(self, borehole_no: str) -> list[dict[str, Any]]:
        return [
            log for log in store.rows("drilling_log")
            if log.get("钻孔编号") == borehole_no
        ]

    def _active_final_log(self, borehole: dict[str, Any]) -> dict[str, Any] | None:
        """返回该钻孔当前有效（未撤销）的末轮证据。"""
        candidates = [
            log for log in self._logs_of(str(borehole.get("钻孔编号", "")))
            if log.get("末轮") and not log.get("已撤销")
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda log: int(log.get("末轮版本", 1)))

    def _receipt_view(self, receipt: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": receipt["id"],
            "钻孔编号": receipt["borehole_no"],
            "所属项目": receipt["project_no"],
            "回执状态": receipt["status"],
            "待补": receipt["pending_correction"],
            "末轮证据日志": receipt["evidence_log_id"],
            "证据版本": receipt["evidence_version"],
            "接班可执行动作": list(receipt["available_actions"]),
            "更正次数": len(receipt["correction_history"]),
            "封孔时间": receipt["sealed_at"],
        }

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        values = values or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        current = entry.get("status")

        if action == "开始钻进":
            if current != "待开孔":
                return None, f"钻孔当前为「{current}」，仅「待开孔」钻孔可开始钻进", None
            entry["status"] = "钻进中"
            entry["pending"] = True
            return entry, "钻孔档案已开始钻进", None

        if action == "确认终孔":
            if current != "钻进中":
                return None, f"钻孔当前为「{current}」，仅「钻进中」钻孔可确认终孔", None
            logs = [log for log in self._logs_of(str(entry.get("钻孔编号", "")))
                    if not log.get("已撤销")]
            if not logs:
                return None, "终孔条件不满足：该孔尚无钻探日志，末轮记录缺失", None
            # 终孔即确定末轮日志：取当前版本最高的有效日志标记为末轮
            final_log = max(logs, key=lambda log: int(log.get("末轮版本", 1)))
            final_log["末轮"] = True
            entry["status"] = "已终孔"
            entry["pending"] = True
            return entry, f"钻孔档案已确认终孔，末轮钻探日志 {final_log['id']} 已锁定", None

        if action == "申请封孔":
            return self._apply_sealing(entry, values)

        if action == "执行封孔":
            return self._complete_sealing(entry)

        return None, f"动作「{action}」不属于{self.MODULE}可执行范围", None

    def _apply_sealing(
        self, entry: dict[str, Any], values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        current = entry.get("status")
        if current != "已终孔":
            # 待开孔/钻进中直接申请或执行封孔都拒绝，且不改变当时钻孔状态
            return None, f"钻孔当前为「{current}」，仅已终孔钻孔可申请封孔，状态保持不变", None

        final_log = self._active_final_log(entry)
        if final_log is None:
            return None, "封孔受理拒绝：缺少末轮钻探日志，不满足终孔交接条件", None

        # 交接用末轮日志必须与申请封孔的工程及孔号一致
        if final_log.get("钻孔编号") != entry.get("钻孔编号"):
            return None, "封孔受理拒绝：末轮日志孔号与申请封孔钻孔不一致", None

        explicit_log_id = values.get("末轮日志id") or values.get("log_id")
        if explicit_log_id not in (None, ""):
            try:
                explicit_log_id = int(explicit_log_id)
            except (TypeError, ValueError):
                return None, "封孔受理拒绝：末轮日志id格式不正确", None
            if explicit_log_id != final_log["id"]:
                named = store.find("drilling_log", explicit_log_id)
                if named is None:
                    return None, f"封孔受理拒绝：钻探日志 {explicit_log_id} 不存在", None
                if named.get("钻孔编号") != entry.get("钻孔编号"):
                    return None, "封孔受理拒绝：指定末轮日志的孔号与申请封孔钻孔不一致", None
                if not named.get("末轮"):
                    return None, f"封孔受理拒绝：钻探日志 {explicit_log_id} 不是末轮日志", None
                if named.get("已撤销"):
                    return None, f"封孔受理拒绝：钻探日志 {explicit_log_id} 已随末轮更正撤销", None
                final_log = named

        if final_log.get("status") != "已审阅":
            return None, (
                f"封孔受理拒绝：末轮日志 {final_log['id']} 状态为「{final_log.get('status')}」，"
                "须审阅通过后方可交接封孔"
            ), None
        if final_log.get("已撤销"):
            return None, f"封孔受理拒绝：末轮日志 {final_log['id']} 已撤销，请先完成末轮更正", None

        # 已办结封孔的钻孔不得再受理第二张回执
        existing = sealing_registry.get_for_borehole(entry["id"])
        if existing is not None and existing["status"] == RECEIPT_FINISHED:
            return None, f"该钻孔封孔已办结（回执{existing['id']}），不能重复申请封孔", None

        receipt, created = sealing_registry.apply(entry, final_log)
        final_log["关联回执"] = receipt["id"]
        view = self._receipt_view(receipt)
        if created:
            return entry, f"封孔申请已受理，交接回执{receipt['id']}在途，可执行封孔", view
        # 并发申请：返回同一张回执，不产生互相冲突的第二张回单
        return entry, f"封孔交接回执{receipt['id']}已在途，本次申请未重复受理", view

    def _complete_sealing(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        receipt = sealing_registry.get_for_borehole(entry["id"])
        if receipt is None:
            return None, "封孔拒绝：未受理封孔交接回执，请先申请封孔，钻孔状态保持不变", None
        if receipt["status"] == RECEIPT_FINISHED:
            # 并发/重复执行封孔：只允许一次生效，后续调用拿到已办结回执且不再变更状态
            return (
                None,
                f"封孔已由回执{receipt['id']}办结，重复执行不再生效",
                self._receipt_view(receipt),
            )

        final_log = self._active_final_log(entry)
        if final_log is None:
            return None, f"封孔拒绝：回执{receipt['id']}缺少有效末轮证据，钻孔状态保持不变", None

        finished = sealing_registry.complete(entry["id"], final_log)
        if finished is None:
            return (
                None,
                f"封孔拒绝：回执{receipt['id']}存在未完成的末轮更正（待补），"
                "请待新末轮日志审阅通过后再执行封孔，钻孔状态保持不变",
                None,
            )

        entry["status"] = "已封孔"
        entry["pending"] = False
        entry["封孔回执"] = finished["id"]
        final_log["关联回执"] = finished["id"]
        return entry, f"封孔已办结，交接回执{finished['id']}已固定末轮证据", self._receipt_view(finished)
