import os

from django.conf import settings

IP_CHOOSER_CC_ROOT_URL = os.environ.get("IP_CHOOSER_CC_ROOT_URL", settings.BK_CC_URL)

# 模板 Agent 统计走「业务拓扑归组」路径的最小模板数阈值；不超过该值时保留逐模板链路
IP_CHOOSER_TOPOLOGY_STAT_THRESHOLD = 10
# 拓扑归组路径下，节点管理 Agent 状态的每批主机数
IP_CHOOSER_TOPOLOGY_AGENT_BATCH_SIZE = 1000
# 合批查询失败时二分降级的下限（主机数），低于该值不再拆分，直接标记未知
IP_CHOOSER_TOPOLOGY_AGENT_FLOOR = 100
# 拓扑归组路径下并发查询 Agent 状态的批次数（与下游共享设施保持同一量级）
IP_CHOOSER_TOPOLOGY_AGENT_CONCURRENCY = 4
# 合批查询失败时二分降级的最大拆分深度（避免故障时重试放大）
IP_CHOOSER_TOPOLOGY_AGENT_MAX_SPLIT_DEPTH = 3
