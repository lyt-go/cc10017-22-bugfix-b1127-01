"""封孔交接回执注册中心。

封孔不再是钻孔记录上一次未经检查的状态跳转，而是一份独立的交接回执：
值班人在钻孔完成终孔、末轮钻探日志审阅通过后申请封孔，回执在「在途」与
「已办结」两个状态之间流转，接班班组凭回执继续补充或查询封孔依据。

回执持有末轮证据快照，保证已封孔记录始终能追溯到一份符合终孔条件且未同时
撤销的末轮证据；末轮更正会撤销旧证据、提升证据版本并把回执置为待补，避免
迟到的审阅回单与更正资料互相冲突。

注册中心本身不进入 18 个业务模块表，仅作为封孔交接的领域登记处，全程加锁，
保证现场两人并发操作同一笔合法封孔时只有一次封孔生效。
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

# 回执状态
RECEIPT_IN_TRANSIT = "在途"
RECEIPT_FINISHED = "已办结"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def available_actions(receipt: dict[str, Any]) -> list[str]:
    """接班班组拿到该回执后还能执行的动作。"""
    if receipt["status"] == RECEIPT_FINISHED:
        return ["查询回执"]
    actions = ["末轮更正", "查询回执"]
    if not receipt["pending_correction"]:
        # 末轮证据齐备时，现场班组才能据此执行封孔
        actions.append("执行封孔")
    return actions


class SealingReceiptRegistry:
    """封孔交接回执的内存登记处，按钻孔维度保证一笔封孔只有一张有效回执。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._receipts: list[dict[str, Any]] = []
        self._seq = 0

    def reset(self) -> None:
        with self._lock:
            self._receipts.clear()
            self._seq = 0

    def _next_id(self) -> str:
        self._seq += 1
        return f"FH-{self._seq:04d}"

    @staticmethod
    def _build_receipt(
        receipt_id: str,
        borehole: dict[str, Any],
        evidence: dict[str, Any],
        *,
        status: str,
        sealed_at: str | None,
    ) -> dict[str, Any]:
        receipt = {
            "id": receipt_id,
            "borehole_id": borehole["id"],
            "borehole_no": borehole.get("钻孔编号", ""),
            "project_no": borehole.get("所属项目", ""),
            "evidence_log_id": evidence["id"],
            "evidence_version": int(evidence.get("末轮版本", 1)),
            # 证据快照固定在回执上，后续日志更正不会改写已办结封孔的依据
            "evidence_snapshot": {
                "log_id": evidence["id"],
                "钻孔编号": evidence.get("钻孔编号", ""),
                "钻进回次": evidence.get("钻进回次", ""),
                "进尺深度(m)": evidence.get("进尺深度(m)", ""),
                "记录人": evidence.get("记录人", ""),
                "记录时间": evidence.get("记录时间", ""),
                "status": evidence.get("status", ""),
                "末轮": bool(evidence.get("末轮")),
                "已撤销": bool(evidence.get("已撤销")),
            },
            "status": status,
            "pending_correction": False,
            "correction_history": [],
            "created_at": _now(),
            "sealed_at": sealed_at,
        }
        receipt["available_actions"] = available_actions(receipt)
        return receipt

    def seed_finished(self, borehole: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
        """为示例数据中历史已封孔钻孔补登一份已办结回执。"""
        with self._lock:
            receipt_id = self._next_id()
            receipt = self._build_receipt(
                receipt_id, borehole, evidence,
                status=RECEIPT_FINISHED, sealed_at=_now(),
            )
            self._receipts.append(receipt)
            return receipt

    def apply(
        self, borehole: dict[str, Any], evidence: dict[str, Any]
    ) -> tuple[dict[str, Any], bool]:
        """申请封孔：登记在途回执。

        同一钻孔已有在途回执时幂等返回原回执（不产生互相冲突的第二张回单），
        返回值第二项表示是否本次新建。
        """
        with self._lock:
            existing = self.get_for_borehole(borehole["id"])
            if existing is not None and existing["status"] == RECEIPT_IN_TRANSIT:
                return existing, False
            receipt_id = self._next_id()
            receipt = self._build_receipt(
                receipt_id, borehole, evidence,
                status=RECEIPT_IN_TRANSIT, sealed_at=None,
            )
            self._receipts.append(receipt)
            return receipt, True

    def get(self, receipt_id: str) -> dict[str, Any] | None:
        with self._lock:
            for receipt in self._receipts:
                if receipt["id"] == receipt_id:
                    return receipt
            return None

    def get_for_borehole(self, borehole_id: int) -> dict[str, Any] | None:
        with self._lock:
            for receipt in self._receipts:
                if receipt["borehole_id"] == borehole_id:
                    return receipt
            return None

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._receipts)

    def register_correction(
        self, borehole_id: int, old_log_id: int, new_log_id: int, reason: str
    ) -> dict[str, Any] | None:
        """末轮更正：撤销旧末轮证据，回执转入待补并记录更正历史。"""
        with self._lock:
            receipt = self.get_for_borehole(borehole_id)
            if receipt is None or receipt["status"] != RECEIPT_IN_TRANSIT:
                return None
            receipt["correction_history"].append({
                "seq": len(receipt["correction_history"]) + 1,
                "old_log_id": old_log_id,
                "new_log_id": new_log_id,
                "reason": reason,
                "time": _now(),
            })
            receipt["pending_correction"] = True
            receipt["available_actions"] = available_actions(receipt)
            return receipt

    def bind_new_evidence(self, borehole_id: int, evidence: dict[str, Any]) -> dict[str, Any] | None:
        """末轮更正后绑定新的末轮证据（此时新证据尚未审阅，回执保持待补）。"""
        with self._lock:
            receipt = self.get_for_borehole(borehole_id)
            if receipt is None:
                return None
            receipt["evidence_log_id"] = evidence["id"]
            receipt["evidence_version"] = int(evidence.get("末轮版本", 1))
            return receipt

    def mark_evidence_reviewed(
        self, borehole_id: int, log_id: int
    ) -> dict[str, Any] | None:
        """新末轮证据审阅通过后解除待补；旧版本迟到的审阅不影响当前回执。"""
        with self._lock:
            receipt = self.get_for_borehole(borehole_id)
            if receipt is None:
                return None
            if receipt["evidence_log_id"] != log_id:
                # 迟到的已审阅回单属于被撤销的旧版本，不能覆盖当前待补状态
                return receipt
            if receipt["status"] == RECEIPT_IN_TRANSIT:
                receipt["pending_correction"] = False
                receipt["available_actions"] = available_actions(receipt)
            return receipt

    def complete(self, borehole_id: int, evidence: dict[str, Any]) -> dict[str, Any] | None:
        """执行封孔：在途且无待补的回执办结，固定末轮证据快照。

        已办结或不存在回执时返回 None，由调用方拒绝重复/非法封孔，从而保证
        同一笔封孔并发操作时只有一次生效。
        """
        with self._lock:
            receipt = self.get_for_borehole(borehole_id)
            if receipt is None or receipt["status"] != RECEIPT_IN_TRANSIT:
                return None
            if receipt["pending_correction"]:
                return None
            if receipt["evidence_log_id"] != evidence["id"] or evidence.get("已撤销"):
                return None
            receipt["status"] = RECEIPT_FINISHED
            receipt["sealed_at"] = _now()
            receipt["evidence_snapshot"] = {
                "log_id": evidence["id"],
                "钻孔编号": evidence.get("钻孔编号", ""),
                "钻进回次": evidence.get("钻进回次", ""),
                "进尺深度(m)": evidence.get("进尺深度(m)", ""),
                "记录人": evidence.get("记录人", ""),
                "记录时间": evidence.get("记录时间", ""),
                "status": evidence.get("status", ""),
                "末轮": bool(evidence.get("末轮")),
                "已撤销": bool(evidence.get("已撤销")),
            }
            receipt["available_actions"] = available_actions(receipt)
            return receipt


# 进程内单例
sealing_registry = SealingReceiptRegistry()


def seed_legacy_receipts() -> None:
    """为示例数据中历史已封孔钻孔补登已办结回执。

    已封孔记录必须能追溯一份符合终孔条件且未撤销的末轮证据：引导时取该钻孔
    已审阅、未撤销的末轮日志作为证据快照。
    """
    # 延迟导入，避免与 store 模块产生循环依赖
    from app.store import store

    for borehole in store.rows("borehole_record"):
        if borehole.get("status") != "已封孔":
            continue
        if sealing_registry.get_for_borehole(borehole["id"]) is not None:
            continue
        evidence = None
        for log in store.rows("drilling_log"):
            if log.get("钻孔编号") != borehole.get("钻孔编号"):
                continue
            if not log.get("末轮") or log.get("已撤销"):
                continue
            if log.get("status") != "已审阅":
                continue
            if evidence is None or int(log.get("末轮版本", 1)) > int(evidence.get("末轮版本", 1)):
                evidence = log
        if evidence is not None:
            receipt = sealing_registry.seed_finished(borehole, evidence)
            evidence["关联回执"] = receipt["id"]
            borehole["封孔回执"] = receipt["id"]
