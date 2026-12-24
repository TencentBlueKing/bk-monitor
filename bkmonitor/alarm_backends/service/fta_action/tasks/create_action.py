import copy
import logging
import math
import time
import json

from django.conf import settings
from django.utils.translation import gettext as _
from elasticsearch import ConflictError

from alarm_backends.constants import CONST_SECOND
from alarm_backends.core.alert import Alert, AlertCache
from alarm_backends.core.alert.alert import AlertKey
from alarm_backends.core.cache.action_config import ActionConfigCacheManager
from alarm_backends.core.cache.subscribe import SubscribeCacheManager
from alarm_backends.core.cache.assign import AssignCacheManager
from alarm_backends.core.cache.key import ACTION_POLL_KEY_LOCK
from alarm_backends.core.cluster import get_cluster_bk_biz_ids
from alarm_backends.core.control.strategy import Strategy
from alarm_backends.core.lock.service_lock import service_lock
from alarm_backends.service.converge.shield.shielder import AlertShieldConfigShielder
from alarm_backends.service.fta_action.double_check import DoubleCheckHandler
from alarm_backends.service.fta_action.tasks.alert_assign import AlertAssigneeManager
from alarm_backends.service.fta_action.tasks.noise_reduce import (
    NoiseReduceRecordProcessor,
)
from alarm_backends.service.fta_action.utils import PushActionProcessor, need_poll
from alarm_backends.core.circuit_breaking.manager import ActionCircuitBreakingManager
from alarm_backends.service.scheduler.app import app
from bkmonitor.action.serializers import ActionPluginSlz
from bkmonitor.documents import AlertDocument, AlertLog
from bkmonitor.documents.base import BulkActionType
from bkmonitor.models import ActionInstance, ActionPlugin
from bkmonitor.utils import extended_json
from bkmonitor.utils.common_utils import count_md5
from constants.action import (
    AssignMode,
    DEFAULT_NOTICE_ACTION,
    ActionNoticeType,
    ActionPluginType,
    ActionSignal,
    IntervalNotifyMode,
    NoticeWay,
    UserGroupType,
    VoiceNoticeMode,
)
from constants.alert import EventSeverity, EventStatus, HandleStage
from core.errors.alarm_backends import LockError
from core.prometheus import metrics

logger = logging.getLogger("fta_action.run")


@app.task(ignore_result=True, queue="celery_action")
def create_actions(
    strategy_id,
    signal,
    alert_ids=None,
    alerts: list[AlertDocument] = None,
    severity=None,
    dimensions=None,
    dimension_hash="",
    relation_id=None,
    execute_times=0,
    is_unshielded=False,
    notice_type=ActionNoticeType.NORMAL,
):
    """
    根据策略产生任务
    :param notice_type: 通知类型
    :param is_unshielded: 是否为解屏蔽
    :param execute_times: 执行次数
    :param strategy_id:策略ID
    :param signal:产生信号
    :param alert_ids:告警ID列表
    :param alerts: 告警列表
    :param severity: 告警级别，如果为None, 则默认用告警级别最严重的alert填充
    :param dimensions: 策略匹配维度, 默认为列表，包含key， value, display_key, display_value
    :param dimension_hash: 维度hash
    :param relation_id: 关联的ID
    :return:
    """
    exc = None
    actions = []
    if is_unshielded:
        notice_type = ActionNoticeType.UNSHILEDED

    public_labels = {"strategy_id": metrics.TOTAL_TAG, "signal": signal, "run_type": "once", "notice_type": notice_type}

    alert_id = alerts[0].id if alerts else alert_ids[0]
    logger.info("[create actions(begin)](%s) for alert(%s)", notice_type, alert_id)

    try:
        with metrics.ACTION_CREATE_PROCESS_TIME.labels(**public_labels).time():
            actions = CreateActionProcessor(
                strategy_id,
                signal,
                alert_ids,
                alerts,
                severity,
                dimensions,
                dimension_hash,
                relation_id,
                execute_times,
                is_unshielded,
                notice_type,
            ).do_create_actions()
        logger.info("[create actions(end)](%s) for alert(%s), action count(%s)", notice_type, alert_id, len(actions))
    except BaseException as e:
        exc = e
        logger.exception("create actions for alert(%s) failed: %s", alert_id, e)

    metrics.ACTION_CREATE_PROCESS_COUNT.labels(
        status=metrics.StatusEnum.from_exc(exc), exception=exc, **public_labels
    ).inc()
    metrics.ACTION_CREATE_PUSH_COUNT.labels(**public_labels).inc(len(actions))
    metrics.report_all()

    return actions


@app.task(ignore_result=True, queue="celery_interval_action")
def create_interval_actions(
    strategy_id,
    signal,
    alert_ids=None,
    alerts: list[AlertDocument] = None,
    severity=None,
    dimensions=None,
    dimension_hash="",
    relation_id=None,
    execute_times=0,
):
    exc = None
    actions = []

    public_labels = {
        "strategy_id": strategy_id,
        "signal": signal,
        "run_type": "interval",
        "notice_type": ActionNoticeType.NORMAL,
    }

    alert_id = alerts[0].id if alerts else alert_ids[0]
    logger.info("do create polled actions for alert(%s), relation_id(%s)", alert_id, relation_id)

    try:
        with metrics.ACTION_CREATE_PROCESS_TIME.labels(**public_labels).time():
            actions = CreateActionProcessor(
                strategy_id, signal, alert_ids, alerts, severity, dimensions, dimension_hash, relation_id, execute_times
            ).do_create_actions()
        logger.info("create polled actions(%s) for alert(%s)", len(actions), alert_id)
    except BaseException as e:
        exc = e
        logger.exception("create polled actions for alert(%s) failed: %s", alert_id, e)

    metrics.ACTION_CREATE_PROCESS_COUNT.labels(
        status=metrics.StatusEnum.from_exc(exc), exception=exc, **public_labels
    ).inc()
    metrics.ACTION_CREATE_PUSH_COUNT.labels(**public_labels).inc(len(actions))
    metrics.report_all()

    return actions


def check_create_poll_action():
    """
    周期创建循环通知任务
    :return:
    """
    try:
        polled_action_interval = int(getattr(settings, "POLLED_ACTION_INTERVAL", CONST_SECOND * 30))
    except BaseException as error:  # NOCC:broad-except(设计如此:)
        logger.info("get polled_action_interval from settings failed(), use default interval", str(error))
        polled_action_interval = CONST_SECOND * 30
    for interval in range(0, 60, polled_action_interval):
        check_create_poll_action_10_secs.apply_async(countdown=interval, expires=120)


@app.task(ignore_result=True, queue="celery_action_cron")
def check_create_poll_action_10_secs():
    """
    每10s进行一次数据查询
    :return:
    """
    try:
        with service_lock(ACTION_POLL_KEY_LOCK):
            CreateIntervalActionProcessor().process()
    except LockError:
        # 加锁失败
        logger.info("[get service lock fail] check_create_poll_action. will process later")
        return
    except BaseException as e:  # NOCC:broad-except(设计如此:)
        logger.exception(f"[process error] check_create_poll_action, reason：{str(e)}")
        return


class CreateIntervalActionProcessor:
    def __init__(self):
        self.polled_actions = []
        self.finished_actions = []
        self.polled_alerts = []
        self.need_polled_actions = {}

    def process(self):
        # 检查需要创建周期任务的内容
        self.check_polled_actions()
        # 创建周期任务
        self.create_interval_action()

        logger.info(
            f"check_create_poll_action need_polled_actions({len(self.need_polled_actions.keys())}), polled_actions({len(self.polled_actions)}) finished_actions({len(self.finished_actions)})"
        )

    def check_polled_actions(self):
        """
        检查所有需要轮询的任务
        :return:
        """
        bk_biz_ids = set(get_cluster_bk_biz_ids())
        action_instances = ActionInstance.objects.filter(need_poll=True, is_polled=False).only(
            "id",
            "need_poll",
            "is_polled",
            "inputs",
            "action_config_id",
            "execute_times",
            "strategy_id",
            "signal",
            "alerts",
            "alert_level",
            "dimensions",
            "dimension_hash",
            "strategy_relation_id",
            "end_time",
            "is_parent_action",
        )
        checked_alerts = []
        for action_instance in action_instances:
            # 仅处理集群内的业务
            if action_instance.bk_biz_id not in bk_biz_ids:
                continue
            action_config = ActionConfigCacheManager.get_action_config_by_id(config_id=action_instance.action_config_id)
            action_instance.action_config = action_config
            self.check_finished_actions(checked_alerts, action_instance)
            self.check_interval_matched_actions(action_instance, action_config)

    def create_interval_action(self):
        """
        创建周期任务
        :return:
        """
        polled_alert_docs = {alert.id: alert for alert in AlertDocument.mget(ids=self.polled_alerts)}
        for action_id, action_instance in self.need_polled_actions.items():
            # 当上一次任务结束时间已经满足了轮转，则需要创建任务
            alert = polled_alert_docs.get(action_instance.alerts[0], None)
            if alert and alert.is_dispatch_noise:
                self.finished_actions.append(action_id)
                continue
            alert_latest_time = alert.latest_time if alert else 0
            previous_time = action_instance.inputs.get("alert_latest_time", 0)
            if alert and action_instance.is_parent_action and action_instance.inputs.get("shield_source_time"):
                alert_latest_time = getattr(alert.extra_info, "latest_abnormal_event_time", 0) or alert_latest_time
                previous_time = action_instance.inputs["shield_source_time"]

            if previous_time < alert_latest_time and alert.status_detail == EventStatus.ABNORMAL:
                # 当前周期通知的最近异常点一定要大于历史异常点
                # 当前告警的具体状态一定， 存在恢复中状态的周期通知不需要发送
                create_interval_actions.delay(
                    action_instance.strategy_id,
                    action_instance.signal,
                    action_instance.alerts,
                    severity=action_instance.alert_level,
                    dimensions=action_instance.dimensions,
                    dimension_hash=action_instance.dimension_hash,
                    relation_id=action_instance.strategy_relation_id,
                    execute_times=action_instance.execute_times,
                )
                self.polled_actions.append(action_id)

        # 更新DB的数据，已经轮询的，设置为已经轮询，不需要轮询的，直接取消
        ActionInstance.objects.filter(id__in=self.polled_actions).update(is_polled=True)
        ActionInstance.objects.filter(id__in=self.finished_actions).update(need_poll=False)

    def check_finished_actions(self, checked_alerts: list, action_instance):
        check_key = f"{action_instance.alerts[0]}_{action_instance.action_config_id}"
        if check_key in checked_alerts:
            # 增加检测机制，每个alert对应的action类型仅保留一个同类型的周期任务
            self.finished_actions.append(action_instance.id)
            return
        checked_alerts.append(check_key)
        if not need_poll(action_instance):
            # 不需要轮询的时候，直接设置为结束
            self.finished_actions.append(action_instance.id)

    def check_interval_matched_actions(self, action_instance, action_config):
        """
        判断周期间隔是否已经达到
        """
        if action_instance.id in self.finished_actions:
            return
        try:
            execute_config = action_config["execute_config"]["template_detail"]
        except KeyError as error:
            logger.error("No execute_config params in action_config %s error %s", action_config, str(error))
            return
        except TypeError as error:
            logger.error("type error execute_config params in action_config %s error %s", action_config, str(error))
            return
        notify_interval = self.calc_action_interval(execute_config, action_instance)
        if notify_interval <= 0 or int(action_instance.end_time.timestamp()) + notify_interval > int(time.time()):
            # 不满足创建周期任务条件的时候，直接返回
            return

        self.need_polled_actions.update({action_instance.id: action_instance})
        self.polled_alerts.extend(action_instance.alerts)

    @staticmethod
    def calc_action_interval(execute_config, action_instance: ActionInstance):
        """
        计算周期任务间隔
        :param execute_config: 执行参数
        :param action_instance: 当前的主任务动作
        :return:
        """
        if execute_config.get("need_poll", True) is False:
            return 0

        try:
            notify_interval = int(execute_config.get("notify_interval", 0))
        except TypeError:
            notify_interval = 0

        interval_notify_mode = execute_config.get("interval_notify_mode", IntervalNotifyMode.STANDARD)
        if interval_notify_mode == IntervalNotifyMode.INCREASING:
            # 按照指数级别进行处理
            notify_interval = int(notify_interval * math.pow(2, action_instance.execute_times - 1))
        return notify_interval


class CreateActionProcessor:
    def __init__(
        self,
        strategy_id,
        signal,
        alert_ids=None,
        alerts: list[AlertDocument] = None,
        severity=None,
        dimensions=None,
        dimension_hash="",
        relation_id=None,
        execute_times=0,
        is_unshielded=False,
        notice_type=ActionNoticeType.NORMAL,
    ):
        self.strategy_id = strategy_id
        self.signal = signal
        alert_ids = alert_ids or [alert.id for alert in alerts]
        alert_keys = [AlertKey(alert_id=alert_id, strategy_id=self.strategy_id) for alert_id in alert_ids]
        self.alert_objs = {alert.id: alert for alert in Alert.mget(alert_keys)}
        is_lifecycle_signal = (
            signal in (ActionSignal.ABNORMAL, ActionSignal.NO_DATA, ActionSignal.RECOVERED, ActionSignal.CLOSED)
            and relation_id is None
            and not execute_times
            and not is_unshielded
            and notice_type == ActionNoticeType.NORMAL
        )
        self.alerts = [
            AlertDocument(**alert.data)
            for alert in self.alert_objs.values()
            if not alert.shield_end_close
            and (not alert.is_dispatch_noise or is_lifecycle_signal)
            and not (notice_type == ActionNoticeType.UPGRADE and alert.is_dispatch_suppressed)
            and alert.is_valid_handle(execute_times, relation_id)
        ]
        self.is_alert_shielded = False
        self.historical_shield_ids = {}
        self.shield_detail = ""
        self.alert_ids = [alert.id for alert in self.alerts]
        self.severity = severity or (self.alerts[0].severity if self.alerts else None)
        self.dimensions = dimensions
        self.dimension_hash = dimension_hash
        self.relation_id = relation_id
        self.execute_times = execute_times
        self.is_unshielded = is_unshielded
        self.strategy = Strategy(strategy_id).config or (self.alerts[0].strategy if self.alerts else {})
        self.generate_uuid = self.get_generate_uuid()
        self.noise_reduce_result = False
        self._notice_noise_reduce_processed = False
        self.notice = {}
        self.notice_type = notice_type

    def get_generate_uuid(self):
        md5_elements = [self.strategy_id, self.signal, self.alert_ids, int(time.time())]
        if self.relation_id:
            # 当带有特定的套餐关系， 也需要特别记录
            md5_elements.append(self.relation_id)

        return count_md5(md5_elements)

    def _merge_notify_info(self, target_notify_info: dict, source_notify_info: dict):
        """
        合并两个通知信息字典，去重处理
        :param target_notify_info: 目标通知信息字典
        :param source_notify_info: 源通知信息字典
        """
        for notice_way, users in source_notify_info.items():
            if notice_way not in target_notify_info:
                target_notify_info[notice_way] = []

            # 去重：避免同一用户在同一渠道重复通知
            for user in users:
                if user not in target_notify_info[notice_way]:
                    target_notify_info[notice_way].append(user)

    def _get_merged_notice_details(self, assignee_manager, *, dispatch_suppressed=False):
        """合并默认、分派和订阅接收人，并保证主通知优先于关注通知。"""
        if dispatch_suppressed:
            # 跳过普通主送、关注和负责人回退，保留独立订阅。
            notify_info, follow_notify_info = {}, {}
        else:
            notify_info = assignee_manager.get_notify_info()
            follow_notify_info = assignee_manager.get_notify_info(user_type=UserGroupType.FOLLOWER)
            if not notify_info and self.notice_type != ActionNoticeType.UPGRADE:
                notify_configs = {notice_way: [] for notice_way in follow_notify_info.keys()}
                notify_info = assignee_manager.get_appointee_notify_info(notify_configs)

        subscription_notify_info, subscription_follow_notify_info = assignee_manager.get_subscription_notify_info()
        self._merge_notify_info(notify_info, subscription_notify_info)
        self._merge_notify_info(follow_notify_info, subscription_follow_notify_info)

        for notice_way, receivers in follow_notify_info.items():
            follow_notify_info[notice_way] = [
                receiver for receiver in receivers if receiver not in notify_info.get(notice_way, [])
            ]
        return (notify_info, follow_notify_info), subscription_follow_notify_info

    def get_merged_notice_info(self, assignee_manager):
        merged_notice_info, _ = self._get_merged_notice_details(assignee_manager)
        return merged_notice_info

    @staticmethod
    def has_notice_receivers(notice_info):
        """判断通知信息中是否至少包含一个实际接收人。"""
        for notice_way, receivers in notice_info.items():
            if notice_way == "wxbot_mention_users":
                continue
            for receiver in receivers:
                if isinstance(receiver, list):
                    if any(receiver):
                        return True
                elif receiver:
                    return True
        return False

    def process_notice_noise_reduce(self, alert):
        """在首个实际创建的普通通知动作前执行一次降噪。"""
        if self.notice_type == ActionNoticeType.UPGRADE or self._notice_noise_reduce_processed:
            return
        self._notice_noise_reduce_processed = True
        self.noise_reduce_result = NoiseReduceRecordProcessor(
            self.notice,
            self.signal,
            self.strategy_id,
            alert,
            self.generate_uuid,
        ).process()

    def get_action_relations(self):
        # 获取对应signal的 处理套餐/告警通知配置
        if self.strategy:
            actions = copy.deepcopy(self.strategy.get("actions", []))
            self.notice = copy.deepcopy(self.strategy.get("notice", {}))
        else:
            # 没有策略的，按默认规则发送通知
            self.notice = copy.deepcopy(DEFAULT_NOTICE_ACTION)
            actions = []

        if self.notice.get("config_id") is not None:
            # 订阅只能在具体告警上判断是否命中，因此通知关系不能在策略级提前丢弃。
            actions.append(self.notice)

        if self.relation_id:
            # 指定了关联关系，默认用指定的关联关系
            actions = [action for action in actions if action["id"] == self.relation_id]

        # 根据信号过滤处理动作
        actions = [action for action in actions if self.signal in action["signal"]]
        return actions

    def get_alert_shield_result(self):
        """
        获取告警的屏蔽状态
        :return:
        """
        for alert in self.alerts:
            # 关联多告警的内容，只要有其中一个不满足条件，直接就屏蔽
            try:
                shielder = AlertShieldConfigShielder(alert)
                if shielder.is_matched():
                    self.shield_detail = extended_json.loads(shielder.detail).get("message", "")
                    return True, shielder.list_shield_ids()
            except Exception as error:
                logger.exception("check alert(%s) shield status failed ,error is %s", alert.id, str(error))
        return False, []

    def is_alert_status_valid(self, alert):
        """
        判断当前告警是否需要执行
        :param alert:
        :return:
        """
        if self.signal == ActionSignal.ACK:
            if not alert.is_ack_noticed:
                # 如果当前信息为确认通知并且没有发送过，则一定执行
                return True
            return False

        # 故障生成时，默认有效
        if self.signal == ActionSignal.INCIDENT:
            return True

        compared_status = EventStatus.ABNORMAL if self.signal == ActionSignal.NO_DATA else self.signal.upper()
        if alert.is_ack or (alert.status != compared_status):
            # 告警已经确认
            desc = _("用户已确认当前告警，系统自动忽略所有的通知和处理套餐的执行")
            current_timestamp = int(time.time())
            if not alert.is_ack:
                # 如果当前告警处理时延在1min以内，需要执行通知。
                if alert.begin_time + CONST_SECOND * 60 > current_timestamp:
                    return True

                desc = _("当前告警状态发生变化，系统自动忽略{}的所有通知和处理套餐的执行").format(
                    ActionSignal.ACTION_SIGNAL_DICT.get(self.signal)
                )
            action_log = dict(
                op_type=AlertLog.OpType.ACTION,
                alert_id=[alert.id],
                description=desc,
                time=current_timestamp,
                create_time=current_timestamp,
                event_id=current_timestamp,
            )
            AlertLog.bulk_create([AlertLog(**action_log)])
            return False
        return True

    def alert_assign_handle(self, alert, action_configs, origin_actions, itsm_actions):
        """
        分派操作
        :param alert:
        :param action_configs:
        :param origin_actions:
        :param itsm_actions:
        :return:
        """
        # 注： 指定了处理动作的情况下， 不需要进行分派，主要是webhook回调
        assign_mode = self.notice["options"].get("assign_mode")
        assign_labels = {
            "bk_biz_id": alert.event.bk_biz_id,
            "assign_type": "action",
            "notice_type": self.notice_type,
            "alert_source": getattr(alert.event, "plugin_id", ""),
        }
        with metrics.ALERT_ASSIGN_PROCESS_TIME.labels(**assign_labels).time():
            exc = None
            assignee_manager = None
            try:
                assignee_manager = AlertAssigneeManager(
                    alert,
                    self.notice["user_groups"],
                    assign_mode,
                    self.notice["options"].get("upgrade_config", {}),
                    notice_type=self.notice_type,
                )
                assign_labels.update({"rule_group_id": assignee_manager.matched_group})
            except BaseException as error:
                assign_labels.update({"rule_group_id": None})
                exc = error
                logger.exception("[alert assign error] alert(%s) assign failed, error info %s", alert.id, str(error))
            assign_labels["status"] = metrics.StatusEnum.from_exc(exc)

        metrics.ALERT_ASSIGN_PROCESS_COUNT.labels(**assign_labels).inc()
        if (
            not alert.is_dispatch_suppressed
            and self.execute_times == 0
            and self.notice_type != ActionNoticeType.UPGRADE
            and exc is None
        ):
            # 创建流程单据，仅第一次分派的时候进行操作
            for itsm_action_id in assignee_manager.itsm_actions.keys():
                if str(itsm_action_id) not in action_configs:
                    action_configs[str(itsm_action_id)] = ActionConfigCacheManager.get_action_config_by_id(
                        itsm_action_id
                    )
                if str(itsm_action_id) not in origin_actions:
                    # 不在告警处理中，直接添加
                    itsm_actions.append({"config_id": itsm_action_id, "id": 0, "options": {}})
        return assignee_manager

    @classmethod
    def is_action_config_valid(cls, alert, action_config, config_id, suspected_pending=False):
        """
        当前处理套餐是否有效
        :param alert:
        :param action_config:
        :param config_id:
        :param suspected_pending: 缓存未命中且未经 DB 确认删除时为 True(疑似配置尚未生效, 将自动重试)
        :return:
        """
        if action_config and action_config.get("is_enabled"):
            return True
        current_timestamp = int(time.time())
        if suspected_pending:
            # 缓存未命中但未经 DB 确认删除(兜底关闭/兜底异常等): 疑似配置尚未生效, 不写"已删除"误导文案
            description = _("处理套餐【{}】配置尚未生效，已跳过本次处理（将自动重试）").format(config_id)
        else:
            description = _("处理套餐【{}】已经被删除或禁用，系统自动忽略该处理").format(
                (action_config or {}).get("name") or config_id
            )
        action_log = dict(
            op_type=AlertLog.OpType.ACTION,
            alert_id=[alert.id],
            description=description,
            time=current_timestamp,
            create_time=current_timestamp,
            event_id=current_timestamp,
        )
        AlertLog.bulk_create([AlertLog(**action_log)])
        return False

    def resolve_missing_action_config(self, config_id):
        """
        缓存未命中时的处理套餐兜底解析。

        仅当所属策略近期变更(GATE_WINDOW 内)时才回查 DB: 这种缺失大概率是新建/克隆策略的套餐
        尚未刷入 action_config 缓存(传播延迟), 而非真的删除/停用; 命中则写回缓存供后续复用,
        DB 也无则写短 TTL 负缓存避免反复回查(防穿透)。稳定老策略的缓存缺失维持原行为(判无效、
        不查 DB), 从而不会被穿透。

        :return: (action_config, suspected_pending)
            action_config 为解析到的配置 dict(命中)或 {}(未命中);
            suspected_pending 为 True 表示无法确认是否真删(疑似尚未生效, 文案提示自动重试)。
        """
        if not getattr(settings, "ACTION_CONFIG_CACHE_DB_FALLBACK_ENABLED", True):
            return {}, False
        strategy_update_time = (self.strategy or {}).get("update_time")
        if not strategy_update_time:
            return {}, False
        gate_window = int(getattr(settings, "ACTION_CONFIG_CACHE_FALLBACK_GATE_WINDOW", 600))
        delta = int(time.time()) - int(strategy_update_time)
        if delta > gate_window:
            # 稳定老策略 + 缓存缺失 = 真删/真禁, 不回查 DB, 防止缓存穿透
            return {}, False
        try:
            db_config = ActionConfigCacheManager.get_action_config_from_db(config_id)
        except Exception:  # pylint: disable=broad-except
            logger.exception(
                "[create actions] action_config(%s) db fallback error, strategy(%s)",
                config_id,
                self.strategy_id,
            )
            # 回查异常: 无法确认是否真删, 标记疑似尚未生效(将自动重试), 不写负缓存
            return {}, True
        if db_config:
            ActionConfigCacheManager.set_action_config_cache(config_id, db_config)
            logger.info(
                "[create actions] action_config(%s) cache-miss; strategy(%s) updated %ss ago; "
                "db fallback HIT, cache repopulated",
                config_id,
                self.strategy_id,
                delta,
            )
            return db_config, False
        negative_ttl = int(getattr(settings, "ACTION_CONFIG_NEGATIVE_CACHE_TTL", 60))
        ActionConfigCacheManager.set_negative_cache(config_id, negative_ttl)
        logger.info(
            "[create actions] action_config(%s) cache-miss; strategy(%s) updated %ss ago; "
            "db fallback MISS; negative-cached for %ss",
            config_id,
            self.strategy_id,
            delta,
            negative_ttl,
        )
        return {}, False

    def do_create_actions(self):
        if not self.alerts:
            logger.info(
                "[create actions] failed: empty alerts(%s), strategy_id(%s), signal(%s)",
                self.alert_ids,
                self.strategy_id,
                self.signal,
            )
            return []

        logger.info(
            "[create actions]do_create_actions: strategy_id(%s), signal(%s), alert_ids(%s), severity(%s),"
            " execute_times(%s), relation_id(%s)",
            self.strategy_id,
            self.signal,
            self.alert_ids,
            self.severity,
            self.execute_times,
            self.relation_id,
        )
        new_actions = []
        self.is_alert_shielded, shield_ids = self.get_alert_shield_result()
        # 创建推送队列的人员信息
        self.create_message_queue_action(new_actions)

        # 只有旧快照的全局噪声才过滤整条告警。分方向降噪须保留独立订阅和策略套餐。
        self.alerts = [alert for alert in self.alerts if not alert.is_dispatch_noise]
        self.alert_ids = [alert.id for alert in self.alerts]
        if not self.alerts:
            return new_actions

        alert: AlertDocument = self.alerts[0]
        if alert.is_no_data() and self.signal in [ActionSignal.RECOVERED, ActionSignal.CLOSED]:
            # 无数据告警恢复和关闭的时候， 只推送消息队列，不发送通知
            return new_actions

        actions = self.get_action_relations()
        assign_mode = self.notice.get("options", {}).get("assign_mode") or []
        is_subscription_only_notice = (
            len(actions) == 1
            and actions[0].get("id") == self.notice.get("id")
            and not self.notice.get("user_groups")
            and AssignMode.BY_RULE not in assign_mode
        )
        if not actions:
            # 策略配置的notice 和 action 未命中当前的signal
            logger.info(
                "[create actions]ignore: empty config for signal(%s), strategy(%s), alerts %s",
                self.signal,
                self.strategy_id,
                self.alert_ids,
            )
            return new_actions

        # ActionConfig
        action_configs = {
            str(action["config_id"]): ActionConfigCacheManager.get_action_config_by_id(action["config_id"])
            for action in actions
        }
        # ActionConfig.id
        origin_actions: list[str] = list(action_configs.keys())

        # 插件不会有很多项，直接拉全量的数据即可
        action_plugins = {
            str(plugin["id"]): plugin for plugin in ActionPluginSlz(instance=ActionPlugin.objects.all(), many=True).data
        }

        action_instances = []
        # 告警通知人
        alerts_assignee = {}
        # 分派负责人
        alerts_appointee = {}
        # 升级关注人
        alerts_supervisor = {}
        # 关注人
        alerts_follower = {}

        # 根据用户组信息获取人员
        alert_logs = []
        qos_alerts = []
        suppressed_without_receivers = set()
        current_qos_count = 0
        # 单批兜底解析备忘: 每个缺失 config_id 在本批内只解析一次(含 DB-miss/异常/门控关闭等结果),
        # 避免同批多条告警引用同一缺失套餐时反复回查 DB(批内穿透)
        resolved_missing_configs: dict = {}
        for alert in self.alerts:
            alert_dict = alert.to_dict()
            alerts_assignee[alert.id] = alert_dict.get("assignee") or []
            alerts_appointee[alert.id] = alert_dict.get("appointee") or []
            alerts_supervisor[alert.id] = alert_dict.get("supervisor") or []
            alerts_follower[alert.id] = alert_dict.get("follower") or []
            # 进行告警分派
            if not self.is_alert_status_valid(alert):
                # 所有的通知，需要判断信号是否为有效状态
                continue
            itsm_actions = []
            assignee_manager = self.alert_assign_handle(alert, action_configs, origin_actions, itsm_actions)
            # 自动分派负责人只能追加
            # 手动分派的情况下直接覆盖
            supervisors = []
            assignees = []
            if not assignee_manager:
                # 告警分派异常, 搜索日志: [alert assign error]
                continue
            if not assignee_manager.is_matched and not self.strategy_id and not alert.has_ai_or_noise_decision:
                # 后续通知不重算 AI 和噪声，第三方告警若建档时命中过这两类规则仍需处理独立订阅。
                continue
            if alert.is_dispatch_suppressed:
                followers = []
            elif self.notice_type == ActionNoticeType.UPGRADE:
                # 告警升级
                supervisors = assignee_manager.get_supervisors()
                followers = assignee_manager.get_supervisors(user_type=UserGroupType.FOLLOWER)
                # 这里不再做判定，由于可能 action 执行队列堵塞， 导致这里获取到的 supervisor 为空，引起升级告警 action 未创建
                # 仅记录日志
                if not supervisors:
                    logger.warning("notice for alert(%s) get empty supervisor", alert.id)
                is_qos, current_qos_count = self.alert_objs[alert.id].qos_calc(self.signal)
                if is_qos:
                    qos_alerts.append(alert.id)
                    logger.info("ignore to send supervise notice for alert(%s) due to notice qos", alert.id)
                    continue
            else:
                assignees = assignee_manager.get_assignees()
                followers = assignee_manager.get_assignees(user_type=UserGroupType.FOLLOWER)

            # 对历史的内容需要去重
            # TODO 需要确认告警通知人指的时候收集了所有接收到通知的总和吗？
            alerts_assignee[alert.id] = self.get_alert_related_users(assignees + supervisors, alerts_assignee[alert.id])

            # 告警负责人字段，替换为当前的负责人
            if assignees:
                # 如果有新的负责人，才进行更新
                alerts_appointee[alert.id] = assignees

            # 告警升级知会人
            alerts_supervisor[alert.id] = self.get_alert_related_users(supervisors, alerts_supervisor[alert.id])

            # 告警关注人
            alerts_follower[alert.id] = self.get_alert_related_users(followers, alerts_follower[alert.id])

            merged_notice_info = None

            for action in actions + itsm_actions:
                cid = str(action["config_id"])
                action_config = action_configs.get(cid)
                suspected_pending = False
                if not action_config:
                    # 缓存未命中: 若策略近期变更, 大概率是新建/克隆套餐尚未刷入缓存, 回查 DB 兜底。
                    # 本批已解析过的(含未命中)直接复用备忘, 保证每个缺失套餐每批最多回查一次 DB。
                    if cid in resolved_missing_configs:
                        action_config, suspected_pending = resolved_missing_configs[cid]
                    else:
                        action_config, suspected_pending = self.resolve_missing_action_config(action["config_id"])
                        resolved_missing_configs[cid] = (action_config, suspected_pending)
                        if action_config:
                            # 兜底命中的配置回填, 供同批后续告警复用, 避免重复回查
                            action_configs[cid] = action_config
                if not self.is_action_config_valid(alert, action_config, action["config_id"], suspected_pending):
                    continue
                action_plugin = action_plugins.get(str(action_config["plugin_id"]))
                skip_delay = int(action["options"].get("skip_delay", 0))
                current_time = int(time.time())
                # 告警分派中向itsm_actions添加的action不存在signal字段
                if (
                    ActionSignal.ABNORMAL in action.get("signal", [])
                    and current_time - alert["begin_time"] > skip_delay > 0
                ):
                    # 如果当前时间距离告警开始时间，大于skip_delay，则不处理改套餐
                    description = {
                        "config_id": action["config_id"],
                        "action_name": action_config["name"],
                        "action_signal": action["signal"],
                        "skip_delay": skip_delay,
                        "content": f"告警开始时间距离当前时间大于{skip_delay}秒,不处理该套餐",
                    }

                    # 由于并没有实际创建ActionInstance,所以这里的action_instance_id为0
                    action_log = dict(
                        op_type=AlertLog.OpType.ACTION,
                        alert_id=alert.id,
                        description=json.dumps(description, ensure_ascii=False),
                        time=current_time,
                        create_time=current_time,
                        event_id=f"{int(time.time() * 1000)}0",
                    )
                    AlertLog.bulk_create([AlertLog(**action_log)])
                    logger.warning(
                        "[fta_action] AlertID: %s, ActionName: %s, Reason: %s",
                        alert.id,
                        action_config["name"],
                        f"告警开始时间距离当前时间大于{skip_delay}秒,不处理该套餐",
                    )

                    continue

                if action_plugin["plugin_type"] == ActionPluginType.NOTICE:
                    if merged_notice_info is None:
                        merged_notice_info, subscription_follow_notify_info = self._get_merged_notice_details(
                            assignee_manager, dispatch_suppressed=alert.is_dispatch_suppressed
                        )
                        notice_follower_users = []
                        for notice_way, users in subscription_follow_notify_info.items():
                            if notice_way == "wxbot_mention_users" or not users:
                                continue
                            if notice_way == NoticeWay.VOICE:
                                for user_list in users:
                                    notice_follower_users.extend(
                                        user_list if isinstance(user_list, list) else [user_list]
                                    )
                            else:
                                notice_follower_users.extend(users)
                        if notice_follower_users:
                            unique_notice_followers = list(dict.fromkeys(notice_follower_users))
                            alerts_follower[alert.id] = self.get_alert_related_users(
                                unique_notice_followers,
                                alerts_follower[alert.id],
                            )
                            logger.info(
                                "[alert_subscription] alert(%s) subscription followers: %s",
                                alert.id,
                                unique_notice_followers,
                            )
                    notify_info, follow_notify_info = merged_notice_info
                    # 当前通知时段没有接收人时，已有告警组或已命中分派仍需保留父动作，供周期任务后续补发。
                    has_existing_notice_lifecycle = not alert.is_dispatch_suppressed and (
                        bool(self.notice.get("user_groups")) or assignee_manager.overrides_notice
                    )
                    if self.notice_type == ActionNoticeType.UPGRADE:
                        # 只为本轮的升级组保留父动作。所有级别都已通知后无需再建空任务。
                        receivers = (
                            assignee_manager.notice_appointees_object
                            if assignee_manager.overrides_notice
                            else assignee_manager.origin_notice_users_object
                        )
                        has_existing_notice_lifecycle = receivers and (receivers.user_groups or receivers.follow_groups)
                    has_current_receivers = self.has_notice_receivers(notify_info) or self.has_notice_receivers(
                        follow_notify_info
                    )
                    if not has_existing_notice_lifecycle and not has_current_receivers:
                        if alert.is_dispatch_suppressed and len(actions) == 1:
                            suppressed_without_receivers.add(alert.id)
                        logger.info(
                            "[create actions]skip notice action for alert(%s) strategy(%s) signal(%s) "
                            "because no receiver matched",
                            alert.id,
                            self.strategy_id,
                            self.signal,
                        )
                        continue
                    self.process_notice_noise_reduce(alert)

                action_instances.append(
                    self.do_create_action(
                        action_config,
                        action_plugin,
                        alert,
                        action_relation=action,
                        assignee_manager=assignee_manager,
                        shield_ids=shield_ids,
                        notice_info=merged_notice_info,
                    )
                )
            if assignee_manager.match_manager:
                alert_log = assignee_manager.match_manager.get_alert_log()
                if alert_log:
                    alert_logs.append(AlertLog(**alert_log))
        AssignCacheManager.clear()
        # 清理订阅缓存
        SubscribeCacheManager.clear()
        if is_subscription_only_notice and not action_instances:
            # 该通知关系仅为匹配订阅而保留；没有订阅命中时恢复原有早退语义，避免把告警误标为已通知。
            logger.info(
                "[create actions]skip alert document update for subscription-only alerts(%s) because no action created",
                self.alert_ids,
            )
            return new_actions
        if action_instances:
            ActionInstance.objects.bulk_create(action_instances)
            new_actions.extend(
                PushActionProcessor.push_actions_to_queue(
                    self.generate_uuid,
                    alerts=self.alerts,
                    is_shielded=self.is_alert_shielded,
                    need_noise_reduce=self.noise_reduce_result,
                    notice_config=self.notice,
                )
            )

        logger.info(
            "[create actions]do_create_actions finished, strategy_id %s, alerts %s, signal %s, created actions(%s) %s",
            self.strategy_id,
            self.alert_ids,
            self.signal,
            len(new_actions),
            new_actions,
        )
        # 唯一通知被定向阻断且无订阅时也已处理，避免持续异常反复触发首次处理。
        is_handled = bool(
            self.noise_reduce_result or new_actions or suppressed_without_receivers == set(self.alert_ids)
        )
        self.update_alert_documents(
            alerts_assignee, shield_ids, is_handled, alerts_appointee, alerts_supervisor, alerts_follower
        )
        if qos_alerts:
            # 有qos处理记录， 这里只有可能是通知处理的
            alert_logs.append(Alert.create_qos_log(qos_alerts, current_qos_count, len(qos_alerts)))
        if alert_logs:
            AlertLog.bulk_create(alert_logs)

        self._process_issue_aggregation()

        return new_actions

    def _process_issue_aggregation(self):
        """Issue 聚合：为每个告警尝试关联或创建 Issue（与处理套餐并行，不互斥）"""
        if not self.strategy_id or self.signal not in (ActionSignal.ABNORMAL, ActionSignal.NO_DATA):
            return
        try:
            from alarm_backends.service.fta_action.issue_processor import IssueAggregationProcessor

            for alert in self.alerts:
                try:
                    IssueAggregationProcessor(alert, self.strategy).process()
                except Exception:
                    logger.exception(
                        "IssueAggregationProcessor failed: alert_id=%s, strategy_id=%s",
                        alert.id,
                        self.strategy_id,
                    )
        except Exception:
            logger.exception("IssueAggregationProcessor import/init failed, strategy_id=%s", self.strategy_id)

    @staticmethod
    def get_alert_related_users(users: list, alert_users: list):
        """
        获取告警相关的负责人并去重
        """
        if not users:
            # 没有新用户的话，直接返回
            return alert_users

        if set(users) == set(alert_users):
            # 如果用户内容一致， 以最近产生的用户顺序为准
            alert_users = users
        else:
            # 不一致的情况下，去重，在添加到原有用户后面
            alert_users.extend([man for man in users if man not in alert_users])
        return alert_users

    def update_alert_documents(
        self, alerts_assignee, shield_ids, is_handled, alerts_appointee, alerts_supervisor, alerts_follower
    ):
        """
        更新告警内容
        :param alerts_appointee: 告警负责人
        :param alerts_assignee: 告警通知人
        :param alerts_supervisor: 告警通知人
        :param shield_ids:
        :param is_handled:
        :return:
        """
        update_alerts = []
        for alert in self.alerts:
            update_data = dict(
                id=alert.id,
                is_handled=is_handled,
                is_ack_noticed=True if self.signal == ActionSignal.ACK else alert.is_ack_noticed,
                handle_stage=[HandleStage.HANDLE] if not self.noise_reduce_result else [HandleStage.NOISE_REDUCE],
                is_shielded=self.is_alert_shielded,
                shield_id=shield_ids,
                severity=alert.severity,
                assignee=alerts_assignee[alert.id],
                appointee=alerts_appointee[alert.id],
                follower=alerts_follower[alert.id],
                supervisor=alerts_supervisor[alert.id],
                extra_info=alert.extra_info,
                assign_tags=alert.assign_tags,
            )
            for key, value in update_data.items():
                setattr(alert, key, value)
            update_alerts.append(AlertDocument(**update_data))
        cached_alerts = [Alert(data=alert.to_dict()) for alert in self.alerts]
        AlertCache.update_alert_to_cache(cached_alerts)
        AlertCache.save_alert_snapshot(cached_alerts)
        for alert_doc, cached_alert in zip(update_alerts, cached_alerts):
            alert_doc.extra_info = cached_alert.extra_info
        retry_times = 0
        while retry_times < 3:
            # 更新alert 的时候，可能会有版本冲突，所以需要做重试处理，最多3次
            try:
                AlertDocument.bulk_create(update_alerts, action=BulkActionType.UPDATE)
                break
            except ConflictError:
                # 版本冲突一般是由于其他进程并发导致，在1分钟的周期任务频率下会比较严重，可以加重试处理
                logger.info(
                    "[update_alert_document] update alert(%s) failed because of version conflict",
                    [ad.id for ad in self.alerts],
                )
                retry_times += 1

    def _check_circuit_breaking_for_message_queue(self):
        """
        检查 message_queue 类型动作的熔断规则
        :return: tuple(valid_alert_ids, circuit_breaking_alert_ids)
        """
        circuit_breaking_manager = ActionCircuitBreakingManager()

        if not circuit_breaking_manager:
            # 如果熔断管理器不可用，返回所有告警ID
            return self.alert_ids, []

        valid_alert_ids = []
        circuit_breaking_alert_ids = []

        for alert in self.alerts:
            # 构建每个告警的熔断检查上下文信息
            context = {
                "strategy_id": self.strategy_id or alert.strategy_id or 0,
                "bk_biz_id": alert.event.bk_biz_id,
                "plugin_type": "message_queue",
            }

            # 获取数据源标签和类型标签
            data_source_label = ""
            data_type_label = ""

            # 优先从策略配置中获取
            if self.strategy and self.strategy.get("items"):
                first_item = self.strategy["items"][0]
                if first_item.get("query_configs"):
                    first_query_config = first_item["query_configs"][0]
                    data_source_label = first_query_config.get("data_source_label", "")
                    data_type_label = first_query_config.get("data_type_label", "")

            if data_source_label:
                context["data_source_label"] = data_source_label
            if data_type_label:
                context["data_type_label"] = data_type_label

            logger.info(
                f"[circuit breaking] [message_queue] checking alert({alert.id}) for create action dimensions: {context}"
            )
            # 检查当前告警是否命中熔断规则
            is_circuit_breaking = circuit_breaking_manager.is_circuit_breaking(**context)

            if is_circuit_breaking:
                circuit_breaking_alert_ids.append(alert.id)
                logger.info(
                    f"[circuit breaking] [message_queue] skip create action for strategy({context['strategy_id']}) "
                    f"alert({alert.id}): circuit breaking"
                )
            else:
                valid_alert_ids.append(alert.id)

        return valid_alert_ids, circuit_breaking_alert_ids

    def create_message_queue_action(self, new_actions: list):
        """
        创建推送k队列的处理记录
        :param new_actions: 新的任务列表
        :return:
        """
        need_message_queue = settings.ENABLE_MESSAGE_QUEUE and settings.MESSAGE_QUEUE_DSN
        if not need_message_queue:
            return

        if self.is_alert_shielded and not settings.ENABLE_PUSH_SHIELDED_ALERT:
            # 当前告警处于屏蔽状态并且不允许推送屏蔽告警，直接忽略
            logger.info(
                "[create actions]ignore push message queue for shielded alert(%s)"
                " because config[ENABLE_PUSH_SHIELDED_ALERT] is %s",
                self.alert_ids,
                settings.ENABLE_PUSH_SHIELDED_ALERT,
            )
            return

        # 检查熔断规则（创建阶段）
        valid_alert_ids, circuit_breaking_alert_ids = self._check_circuit_breaking_for_message_queue()

        # 如果所有告警都被熔断，直接返回
        if not valid_alert_ids:
            logger.info(
                f"[circuit breaking] all alerts({self.alert_ids}) are circuit breaking, "
                f"skip creating message queue action"
            )
            return

        # 如果部分告警被熔断，只为未熔断的告警创建 message_queue 动作
        if circuit_breaking_alert_ids:
            logger.info(
                f"[circuit breaking] partial alerts({circuit_breaking_alert_ids}) are circuit breaking, "
                f"creating message queue action for valid alerts({valid_alert_ids})"
            )

        # 创建动作实例 - 只为未熔断的告警创建 message_queue action
        action_instance = ActionInstance.objects.create(
            alerts=valid_alert_ids,  # 只使用未熔断的告警ID
            signal=self.signal,
            strategy_id=self.strategy_id or 0,
            alert_level=self.severity,
            bk_biz_id=self.alerts[0].event.bk_biz_id,
            dimensions=self.dimensions or [],
            action_plugin={"plugin_type": ActionPluginType.MESSAGE_QUEUE},
        )
        # 只为未熔断的告警推送到执行队列
        valid_alerts = [alert for alert in self.alerts if alert.id in valid_alert_ids]
        PushActionProcessor.push_action_to_execute_queue(action_instance, valid_alerts)
        new_actions.append(action_instance.id)

    def do_create_action(
        self,
        action_config: dict,
        action_plugin: dict,
        alert: AlertDocument,
        action_relation=None,
        assignee_manager=None,
        shield_ids=None,
        notice_info=None,
    ):
        """
        根据套餐配置创建处理记录
        :param assignee_manager: 告警负责人对象
        :param alert: 处理的告警对象
        :param shield_ids: 屏蔽ID
        :param action_relation：关联处理套餐关系
        :param action_config: 套餐配置快照
        :param action_plugin: 套餐类型快照
        :return:
        """
        action_relation = action_relation or {}
        inputs = {
            "alert_latest_time": alert.latest_time,
            "alert_end_time": alert.end_time,
            "is_alert_shielded": self.is_alert_shielded,
            "shield_ids": shield_ids,
            "shield_detail": self.shield_detail,
            "is_unshielded": self.is_unshielded,
            "notice_type": self.notice_type,
            "exclude_notice_ways": action_relation["options"].get("exclude_notice_ways", {}).get(self.signal, []),
            "time_range": "--".join(
                [
                    action_relation["options"].get("start_time", "00:00:00"),
                    action_relation["options"].get("end_time", "23:59:59"),
                ]
            ),
        }
        is_parent_action = False
        alert_level = EventSeverity.REMIND
        try:
            alert_level = alert.severity or int(self.severity)
        except ValueError as error:
            logger.error("Get alert level failed: %s, alerts: %s", str(error), alert.alert_name)
        if action_plugin["plugin_type"] == ActionPluginType.NOTICE:
            # 通知套餐，父 action_instance 创建
            is_parent_action = True
            if self.signal in ActionSignal.ABNORMAL_SIGNAL:
                if not self.is_alert_shielded and alert.id not in self.historical_shield_ids:
                    self.historical_shield_ids[alert.id] = AlertShieldConfigShielder.match_historical(
                        alert, getattr(alert.extra_info, "latest_abnormal_event_time", 0)
                    )
                historical_ids = self.historical_shield_ids.get(alert.id)
                inputs["shield_source_time"] = getattr(alert.extra_info, "latest_abnormal_event_time", 0)
                # None 表示未检查/不可用，[] 表示可用规则均未命中，便于回放对账。
                inputs["historical_shield_ids"] = historical_ids
                if historical_ids:
                    inputs["is_alert_shielded"] = True
                    inputs["shield_ids"] = historical_ids
                    inputs["shield_detail"] = _("异常事件发生时命中屏蔽配置({})").format(",".join(historical_ids))
            notify_info, follow_notify_info = notice_info or self.get_merged_notice_info(assignee_manager)
            inputs["notify_info"] = notify_info
            inputs["follow_notify_info"] = follow_notify_info
            # 设置语音通知模式
            voice_notice = (
                action_config.get("execute_config", {})
                .get("template_detail", {})
                .get("voice_notice", VoiceNoticeMode.PARALLEL)
            )
            # 设置语音通知模式(默认为并行)
            inputs["voice_notice_mode"] = voice_notice
        try:
            # TODO: 如果有更多的处理场景，需要将二次确认的处理提到更前端
            DoubleCheckHandler(alert).handle(inputs)
        except Exception:  # pylint: disable=broad-except
            logger.exception("二次确认发生错误，跳过处理 Alert<%s>", alert)
            # 当二次确认发生任意异常时，不影响原来的处理逻辑
        relation_id = action_relation.get("id") or 0
        if self.signal in ActionSignal.ABNORMAL_SIGNAL and alert.extra_info:
            # 如果处理的时候，记录第一次一次通知时间和通知次数，用来作为记录当前告警是否已经产生通知
            handle_record = {
                "last_time": int(time.time()),
                "is_shielded": inputs["is_alert_shielded"],
                "latest_anomaly_time": inputs.get("shield_source_time") or alert.latest_time,
                "execute_times": self.execute_times + 1,
            }
            if alert.cycle_handle_record:
                history_record = alert.cycle_handle_record.get(str(relation_id))
                if is_parent_action and history_record:
                    if handle_record["latest_anomaly_time"] >= history_record.get("latest_anomaly_time", 0):
                        handle_record["execute_times"] = max(
                            handle_record["execute_times"], history_record["execute_times"]
                        )
                        alert.extra_info["cycle_handle_record"][str(relation_id)] = handle_record
                elif not history_record or (
                    history_record and history_record["execute_times"] < handle_record["execute_times"]
                ):
                    # 如果曾经没有对应的周期记录，则直接赋值
                    # 如果曾经有周期记录，并且当前记录的执行次数小于当前执行次数，则更新
                    alert.extra_info["cycle_handle_record"][str(relation_id)] = handle_record
            else:
                alert.extra_info["cycle_handle_record"] = {str(relation_id): handle_record}

        return ActionInstance(
            alerts=[alert.id],
            signal=self.signal,
            strategy_id=self.strategy_id or alert.strategy_id or 0,
            inputs=inputs,
            alert_level=alert_level,
            is_parent_action=is_parent_action,
            action_config=action_config,
            action_config_id=action_config["id"],
            action_plugin=action_plugin,
            bk_biz_id=alert.event.bk_biz_id or action_config["bk_biz_id"],
            assignee=assignee_manager.get_appointees(action_id=action_config["id"])
            or assignee_manager.get_origin_notice_receivers(),
            generate_uuid=self.generate_uuid,
            dimensions=self.dimensions or [],
            dimension_hash=self.dimension_hash,
            strategy=self.strategy,
            strategy_relation_id=relation_id,
            execute_times=self.execute_times,
        )
