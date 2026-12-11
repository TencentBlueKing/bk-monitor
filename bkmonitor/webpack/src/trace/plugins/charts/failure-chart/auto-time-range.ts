import dayjs from 'dayjs';

/** 按告警起止时间和汇聚周期推算图表的展示时间范围 */
export const createAutoTimeRange = (
  startTime: number,
  endTime: number,
  interval = 60
): { endTime: string; startTime: string } => {
  const INTERVAL_5 = 5 * interval * 1000;
  const INTERVAL_1440 = 1440 * interval * 1000;
  const INTERVAL_60 = 60 * interval * 1000;
  let newStartTime = startTime * 1000;
  let newEndTime = endTime ? endTime * 1000 : Date.now();
  newEndTime = Math.min(newEndTime + INTERVAL_5, newStartTime + INTERVAL_1440);
  let diff = INTERVAL_1440 - (newEndTime - newStartTime);
  if (diff < INTERVAL_5) {
    diff = INTERVAL_5;
  } else if (diff > INTERVAL_60) {
    diff = INTERVAL_60;
  }
  newStartTime -= diff;
  const result = {
    startTime: dayjs.tz(newStartTime).format('YYYY-MM-DD HH:mm:ssZZ'),
    endTime: dayjs.tz(newEndTime).format('YYYY-MM-DD HH:mm:ssZZ'),
  };
  return result;
};
