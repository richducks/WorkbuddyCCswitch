"""Controller 服务化拆分的子服务包（S2-01 起步）。

约定：服务自己持有状态与文件 I/O；Controller 保留既有公开方法签名，
只做委托；会话/CSRF/HTML 路由仍属 console 层，不进入服务。
"""
