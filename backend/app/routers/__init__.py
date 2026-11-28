"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, sealing

# 封孔回执为固定路径，必须先于 /api/{module} 动态路由注册
ROUTERS = [sealing, resource]
