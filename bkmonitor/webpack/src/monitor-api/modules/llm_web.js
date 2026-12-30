import { request } from '../base';

export const listTraces = request('POST', 'apm/llm/list_traces');
export const listSpans = request('POST', 'apm/llm/list_spans');
export const listSessionMessages = request('POST', 'apm/llm/list_session_messages');
export const listFlows = request('POST', 'apm/llm/list_flows');
export const listToolCalls = request('POST', 'apm/llm/list_tool_calls');
export const tokenStatistics = request('POST', 'apm/llm/token_statistics');
export const timeSeries = request('POST', 'apm/llm/time_series');
export const calculateByRange = request('POST', 'apm/llm/calculate_by_range');

export default {
  listTraces,
  listSpans,
  listSessionMessages,
  listFlows,
  listToolCalls,
  tokenStatistics,
  timeSeries,
  calculateByRange,
};
