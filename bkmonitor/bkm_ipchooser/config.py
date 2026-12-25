import os

from django.conf import settings

IP_CHOOSER_CC_ROOT_URL = os.environ.get("IP_CHOOSER_CC_ROOT_URL", settings.BK_CC_URL)

# 模板 Agent 统计走「业务拓扑归组」路径的最小模板数阈值；不超过该值时保留逐模板链路
IP_CHOOSER_TOPOLOGY_STAT_THRESHOLD = 10
# 拓扑归组路径下，拓扑关系分页查询的每页条数
IP_CHOOSER_TOPOLOGY_RELATION_PAGE_SIZE = 1000
# 拓扑归组路径下，节点管理 Agent 状态的每批主机数
IP_CHOOSER_TOPOLOGY_AGENT_BATCH_SIZE = 1000
# 拓扑归组路径下并发查询 Agent 状态的批次数
IP_CHOOSER_TOPOLOGY_AGENT_CONCURRENCY = 8
