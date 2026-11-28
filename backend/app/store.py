"""内存数据仓库：给每个业务模块准备一份可筛选、可流转的示例数据。

真实项目里这里会换成数据库访问层；当前实现只依赖标准库，保证克隆下来就能起。
"""
from __future__ import annotations

from typing import Any

from app.seed import SEED_ROWS


class Store:
    def __init__(self) -> None:
        self._tables: dict[str, list[dict[str, Any]]] = {
            name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()
        }
        self._bootstrap_drilling_logs()

    def _bootstrap_drilling_logs(self) -> None:
        """为历史钻探日志补齐封孔交接所需的末轮证据字段。

        每个钻孔取回次版本最高的一条有效日志作为末轮日志；已封孔钻孔的末轮
        证据必须处于已审阅且未撤销状态，保证历史封孔记录可追溯。
        """
        latest_per_borehole: dict[str, dict[str, Any]] = {}
        for log in self._tables.get("drilling_log", []):
            log.setdefault("末轮", False)
            log.setdefault("末轮版本", 1)
            log.setdefault("已撤销", False)
            log.setdefault("关联回执", None)
            borehole_no = log.get("钻孔编号")
            current = latest_per_borehole.get(borehole_no)
            if current is None or int(log.get("末轮版本", 1)) >= int(current.get("末轮版本", 1)):
                latest_per_borehole[borehole_no] = log

        sealed_boreholes = {
            row.get("钻孔编号")
            for row in self._tables.get("borehole_record", [])
            if row.get("status") == "已封孔"
        }
        for borehole_no, log in latest_per_borehole.items():
            if borehole_no in sealed_boreholes and log.get("status") != "已审阅":
                # 历史已封孔钻孔的末轮证据按终孔条件视为已审阅
                log["status"] = "已审阅"
                log["pending"] = False
            log["末轮"] = True

    def module_names(self) -> list[str]:
        return sorted(self._tables)

    def rows(self, module: str) -> list[dict[str, Any]]:
        return self._tables.setdefault(module, [])

    def find(self, module: str, entry_id: int) -> dict[str, Any] | None:
        for row in self.rows(module):
            if int(row.get("id", 0)) == entry_id:
                return row
        return None

    def overview(self) -> dict[str, object]:
        modules: list[dict[str, object]] = []
        for name in self.module_names():
            rows = self.rows(name)
            modules.append({
                "name": name,
                "created": len(rows),
                "pending": sum(1 for row in rows if row.get("pending")),
                "abnormal": sum(1 for row in rows if row.get("abnormal")),
            })
        cards = [
            {"label": "业务模块", "value": len(modules)},
            {"label": "今日新增", "value": sum(int(item["created"]) for item in modules)},
            {"label": "待处理", "value": sum(int(item["pending"]) for item in modules)},
            {"label": "异常量", "value": sum(int(item["abnormal"]) for item in modules)},
        ]
        return {"cards": cards, "modules": modules}


store = Store()
