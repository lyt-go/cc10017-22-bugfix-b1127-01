"""钻探日志领域服务。

在通用骨架之上承担封孔交接的证据侧规则：
- 提交/审阅/退回按状态机顺序流转，被末轮更正撤销的旧证据拒绝任何后续动作，
  迟到的「已审阅」回单因此不能覆盖更正后的待补状态；
- 「末轮更正」是封孔交接回执的关联入口：撤销旧末轮证据、生成下一版末轮日志，
  并把在途回执置为待补，新末轮审阅通过后再解除待补。
"""
from __future__ import annotations

from typing import Any

from app.sealing import sealing_registry
from app.services.base import BaseModuleService
from app.store import store


class DrillingLogService(BaseModuleService):
    MODULE = "drilling_log"
    ENTITY = "钻探记录"
    LIST_FIELDS = ["钻孔编号", "钻进回次", "进尺深度(m)", "岩芯采取率(%)", "钻进异常", "记录人", "记录时间", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "钻进回次", "进尺深度(m)"]
    STATUS_ORDER = ["待填写", "已填写", "已审阅", "需补充"]
    # 末轮更正不走通用状态跳转，在 run_action 中单独处理
    ACTION_RULES = {"提交日志": "已填写", "审阅通过": "已审阅", "退回补充": "需补充"}
    NEGATIVE_ACTIONS = []

    # 各常规动作允许的前置状态，杜绝跳状态流转
    _ALLOWED_BEFORE: dict[str, tuple[str, ...]] = {
        "提交日志": ("待填写", "需补充"),
        "审阅通过": ("已填写",),
        "退回补充": ("已填写", "已审阅"),
    }

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is not None:
            entry.update({
                "末轮": False,
                "末轮版本": 1,
                "已撤销": False,
                "关联回执": None,
            })
        return entry, missing

    def _find_borehole(self, borehole_no: str) -> dict[str, Any] | None:
        for borehole in store.rows("borehole_record"):
            if borehole.get("钻孔编号") == borehole_no:
                return borehole
        return None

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

        # 已办结封孔的钻孔其钻探阶段已关闭，日志仅可查询，任何状态变更一律拒绝
        borehole = self._find_borehole(str(entry.get("钻孔编号", "")))
        if borehole is not None:
            receipt = sealing_registry.get_for_borehole(borehole["id"])
            if receipt is not None and receipt["status"] != "在途":
                return (
                    None,
                    f"封孔交接回执{receipt['id']}已办结，该钻孔钻探日志仅可查询，"
                    "不能再执行状态变更或末轮更正",
                    self._receipt_view(receipt),
                )

        if action == "末轮更正":
            return self._final_round_correction(entry, values)

        allowed = self._ALLOWED_BEFORE.get(action)
        if allowed is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围", None
        if entry.get("已撤销"):
            return (
                None,
                f"钻探记录 {entry_id} 已随末轮更正撤销，迟到的「{action}」回单不予受理，"
                "请按封孔交接回执补充新一版末轮日志",
                None,
            )
        current = entry.get("status")
        if current not in allowed:
            return None, f"钻探记录当前为「{current}」，不能执行「{action}」", None

        target = self.ACTION_RULES[action]
        entry["status"] = target
        entry["pending"] = target in ("已填写", "需补充")
        entry["abnormal"] = target == "需补充"

        if action == "审阅通过":
            message = "钻探记录已审阅通过"
            receipt_view = None
            borehole = self._find_borehole(str(entry.get("钻孔编号", "")))
            if borehole is not None and entry.get("末轮"):
                receipt = sealing_registry.mark_evidence_reviewed(borehole["id"], entry_id)
                if receipt is not None and receipt["evidence_log_id"] == entry_id:
                    receipt_view = self._receipt_view(receipt)
                    if receipt["pending_correction"]:
                        message += "，但封孔交接回执仍处于待补"
                    else:
                        message += f"，封孔交接回执{receipt['id']}待补已解除、可继续封孔"
            return entry, message, receipt_view
        return entry, f"{self.ENTITY}已{action}", None

    def _final_round_correction(
        self, entry: dict[str, Any], values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        if entry.get("已撤销"):
            return None, "该末轮证据已撤销，不能重复更正", None
        if not entry.get("末轮"):
            return None, "仅末轮钻探日志可发起末轮更正", None

        borehole = self._find_borehole(str(entry.get("钻孔编号", "")))
        if borehole is None:
            return None, "末轮日志对应的钻孔档案不存在，无法关联封孔交接回执", None

        receipt = sealing_registry.get_for_borehole(borehole["id"])
        if receipt is None:
            return None, "不存在封孔交接回执，末轮更正必须关联已受理的封孔申请", None
        if receipt["status"] != "在途":
            return None, f"封孔交接回执{receipt['id']}已办结，仅支持查询，不能再发起末轮更正", None

        reason = str(values.get("更正资料") or values.get("备注说明") or "").strip()
        if not reason:
            return None, "末轮更正必须附更正资料", None

        # 1) 撤销旧末轮证据：旧日志保留可追溯，但不再是有效证据
        entry["已撤销"] = True
        entry["末轮"] = False
        entry["关联回执"] = receipt["id"]
        entry["status"] = "需补充"
        entry["pending"] = True
        entry["abnormal"] = True

        # 2) 生成同一孔号、下一版本的末轮日志，交由记录人重新填写审阅
        rows = store.rows(self.MODULE)
        new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        new_log: dict[str, Any] = {"id": new_id}
        new_log.update({field: entry.get(field) for field in self.LIST_FIELDS})
        new_log.update({
            "status": "待填写",
            "pending": True,
            "abnormal": False,
            "末轮": True,
            "末轮版本": int(entry.get("末轮版本", 1)) + 1,
            "已撤销": False,
            "关联回执": receipt["id"],
            "备注说明": (
                f"末轮更正（回执{receipt['id']}）：{reason}；"
                f"承接已撤销日志 {entry['id']}"
            ),
        })
        rows.append(new_log)

        # 3) 回执登记更正并绑定新证据，进入待补，接班动作不再包含执行封孔
        sealing_registry.register_correction(borehole["id"], entry["id"], new_id, reason)
        sealing_registry.bind_new_evidence(borehole["id"], new_log)
        updated = sealing_registry.get_for_borehole(borehole["id"])

        return (
            new_log,
            f"末轮更正已受理：原末轮证据{entry['id']}已撤销，新末轮日志{new_id}待填写，"
            f"封孔交接回执{receipt['id']}转为待补",
            self._receipt_view(updated),
        )
