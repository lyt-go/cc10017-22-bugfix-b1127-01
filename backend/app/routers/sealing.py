"""封孔交接回执查询接口。

接班班组不直接操作钻孔状态，而是凭回执了解本轮封孔在途还是已经结束、是否待补、
还能执行哪些动作，并据此继续补充末轮证据或查询已办结封孔的依据。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.sealing import sealing_registry

router = APIRouter(prefix="/api/sealing-receipts", tags=["封孔交接回执"])


def _public_view(receipt: dict) -> dict:
    return {
        "id": receipt["id"],
        "borehole_id": receipt["borehole_id"],
        "钻孔编号": receipt["borehole_no"],
        "所属项目": receipt["project_no"],
        "回执状态": receipt["status"],
        "待补": receipt["pending_correction"],
        "末轮证据日志": receipt["evidence_log_id"],
        "证据版本": receipt["evidence_version"],
        "末轮证据快照": receipt["evidence_snapshot"],
        "更正历史": receipt["correction_history"],
        "接班可执行动作": list(receipt["available_actions"]),
        "创建时间": receipt["created_at"],
        "封孔时间": receipt["sealed_at"],
    }


@router.get("")
def list_receipts(
    status: str | None = Query(default=None, description="按回执状态过滤：在途/已办结"),
    borehole_no: str | None = Query(default=None, description="按钻孔编号过滤"),
) -> dict:
    receipts = sealing_registry.list_all()
    if status:
        receipts = [receipt for receipt in receipts if receipt["status"] == status]
    if borehole_no:
        receipts = [receipt for receipt in receipts if receipt["borehole_no"] == borehole_no]
    return {
        "items": [_public_view(receipt) for receipt in receipts],
        "total": len(receipts),
    }


@router.get("/{receipt_id}")
def get_receipt(receipt_id: str) -> dict:
    receipt = sealing_registry.get(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"封孔交接回执 {receipt_id} 不存在")
    return _public_view(receipt)
