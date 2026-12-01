#!/usr/bin/env python3
"""按模块/优先级生成自测执行记录；不启动应用、不执行用例、不修改业务资源。"""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--modules', default='all', help='all或逗号分隔的模块ID，如COLLECT,CLEAN')
    parser.add_argument('--priority', default='all', choices=['all', 'P0', 'P1', 'P2'])
    parser.add_argument('--include-boundary', action='store_true', help='另行纳入占位边界核实，不纳入业务通过率')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    feature_list = read('清单/功能清单.json')['features']
    known_modules = {f['module'] for f in feature_list}
    modules = known_modules if args.modules == 'all' else set(args.modules.split(','))
    unknown = modules - known_modules
    if unknown:
        parser.error('未知模块：' + ','.join(sorted(unknown)))
    allowed_roles = {'atomic', 'boundary'} if args.include_boundary else {'atomic'}
    feature_map = {f['id']: f for f in feature_list if f.get('coverage_role') in allowed_roles}
    all_cases = []
    for path in sorted((ROOT / '测试用例').glob('*.json')):
        all_cases.extend(json.loads(path.read_text(encoding='utf-8')))
    records = []
    selected = []
    for case in all_cases:
        if case['module'] not in modules or (args.priority != 'all' and case['priority'] != args.priority):
            continue
        matching = [feature_map[fid] for fid in case['feature_ids'] if fid in feature_map]
        if not matching:
            continue
        parameters = case.get('parameter_sets')
        if case.get('title', '').startswith('高风险开关笛卡尔组合'):
            parameters = [{'id': x['id'], 'parameters': {k: v for k, v in x.items()
                           if k not in ('id', 'execution_status')}} for x in read('验证方案/结果组合矩阵.json')]
        parameters = parameters or [{'id': case.get('sample_id', case['id']), 'parameters': {}}]
        selected.append(case['id'])
        for param in parameters:
            records.append({
                'instance_id': case['id'] + '::' + param['id'], 'case_id': case['id'],
                'module': case['module'], 'priority': case['priority'],
                'coverage_role': matching[0]['coverage_role'], 'sample_id': param['id'],
                'parameters': param['parameters'], 'entry': case['entry'],
                'preconditions': case['preconditions'], 'steps': case['steps'],
                'expected': case['expected'], 'cleanup': case['cleanup'],
                'source_refs': case['source_refs'], 'document': case.get('document'),
                'actual_checks': [], 'evidence': [], 'request_evidence': [],
                'status': 'not-run', 'defect_id': '', 'blocked_reason': '', 'cleanup_result': '',
            })
    if not records:
        parser.error('所选模块/优先级没有细节用例')
    plan = {
        'schema_version': 1, 'kind': 'manual-execution-plan',
        'notice': '尚未执行。实际操作后逐参数填写证据；边界核实与业务通过率分开。',
        'modules': sorted(modules), 'priority': args.priority,
        'case_count': len(selected), 'instance_count': len(records),
        'environment': read('验证方案/全模块环境模板.json'),
        'definition_sha256': hashlib.sha256(json.dumps(records, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        'records': records,
    }
    output = json.dumps(plan, ensure_ascii=False, indent=2) + '\n'
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists() and args.output.read_text(encoding='utf-8') != output:
        parser.error('输出已存在且内容不同；请使用新路径以免覆盖执行证据')
    args.output.write_text(output, encoding='utf-8')
    print(f'生成{len(selected)}条用例、{len(records)}个独立执行实例：{args.output}（全部not-run）')


if __name__ == '__main__':
    main()
