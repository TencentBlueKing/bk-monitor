#!/usr/bin/env python3
"""生成确定性前端回归数据，不访问网络，不创建业务资源。"""
import argparse
import hashlib
import json
from pathlib import Path


def metrics(value):
    data = value.encode('utf-8')
    return {'utf8_bytes': len(data), 'utf16_units': len(value.encode('utf-16-le')) // 2,
            'sha256': hashlib.sha256(data).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    manifest = {'version': 1, 'description': '合成数据；需适配schema与API包络', 'samples': []}

    def add(sid, log, **extra):
        row = {'fixture_id': sid, 'time': '2026-09-14T00:00:01.123Z',
               'nano': '2026-09-14T00:00:01.123456789Z', 'log': log,
               'status': 0, 'json_text': '{"big":9007199254740993,"zero":0,"flag":false}',
               'payload': {'child': {'value': 'NEEDLE'}, 'flag': False},
               'flat': {'region': 'synthetic'}, **extra}
        rows.append(row)
        manifest['samples'].append({'id': sid, 'log': metrics(log)})

    for n in (999, 1000, 1001, 16383, 16384, 16385, 32767, 32768, 32769):
        value = 'HEAD-' + 'a' * (n - 10) + '-TAIL'
        assert len(value) == n
        add(f'ascii-{n}', value, json_text=json.dumps({'leaf': value}))
    for token, name in [('中', 'cjk'), ('😀', 'emoji')]:
        for n in (32767, 32768, 32769):
            body_bytes = n - 10
            width = len(token.encode('utf-8'))
            value = 'HEAD-' + token * (body_bytes // width) + 'x' * (body_bytes % width) + '-TAIL'
            assert len(value.encode('utf-8')) == n
            add(f'{name}-bytes-{n}', value, json_text=json.dumps({'leaf': value}, ensure_ascii=False))
    add('multiline', 'HEAD\nNEEDLE\r\n中文 😀\n' + 'long-word-' * 200 + '\nTAIL')
    add('empty-values', 'empty variants', payload={'null': None, 'empty': '', 'array': [],
        'object': {}, 'zero': 0, 'false': False, 'stringZero': '0', 'stringFalse': 'false', 'dash': '--'})
    nested = 'NEEDLE'
    for i in range(16, 0, -1):
        nested = {f'level{i}': nested}
    add('depth-16', 'depth fixture', json_text=json.dumps(nested))
    add('full-search', 'HEAD\n' + ('NEEDLE ' + 'a' * 8192 + '\n') * 12 + 'TAIL')
    for suffix in ('1', '123', '123456', '123456789', '123456000', '123000000'):
        add(f'nano-fraction-{suffix}', 'date precision', nano=f'2026-09-14T00:00:01.{suffix}Z')
    for sid, val in [('utc', '2026-09-14T00:00:01.123456789Z'),
                     ('plus08', '2026-09-14T08:00:01.123456789+08:00'),
                     ('minus05', '2026-09-13T19:00:01.123456789-05:00')]:
        add('same-instant-' + sid, 'same instant', nano=val)
    for i in range(len(rows), 120):
        add(f'page-{i + 1:03d}', f'NEEDLE row-{i + 1:03d}', status=i)
    variants = {
        'not_indexable_as_date': ['--', '', None, 'invalid-date'],
        'numeric_time_strings': ['1789344001', '1789344001123', '1789344001123456', '1789344001123456789'],
        'json_text': ['{"unfinished":', '{"trailing":1,}', '[]', '{}',
                      '{"big":9007199254740993,"zero":0,"flag":false}',
                      '<mark>{"n":</mark>123}', '{"n":<mark>123</mark>,"b":<mark>false</mark>}'],
        'front_end_only': {'time': '<mark>2026-09-14T00:00:01.123456789Z</mark>',
                          'literal_dot_key': {'a.b': 'literal', 'a': {'b': 'nested'}},
                          'missing_key': {}},
        'schema_groups': ['date-main', 'date-nanos-main', 'nested', 'flattened',
                          'doc-values-disabled', 'union-A-B', 'virtual-parent-with-children'],
        'faults_to_inject': ['late-pagination-after-query-switch', 'late-row-A-after-row-B',
                            'memory-cache-miss', 'indexeddb-read-error', 'row-key-missing'],
        'full_search_samples': {str(n): 'NEEDLE ' * n for n in (1999, 2000, 2001)},
        'chunk_boundary_search': 'a' * 16382 + 'NEEDLE' + 'b' * 100,
        'note': '受控响应需自行适配当前字段元数据和API包络；不是已实现的Mock服务。',
    }
    files = {'rows.ndjson': ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows),
             'variants.json': json.dumps(variants, ensure_ascii=False, indent=2) + '\n'}
    manifest['rows'] = len(rows)
    manifest['files'] = {name: hashlib.sha256(data.encode()).hexdigest() for name, data in files.items()}
    files['manifest.json'] = json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
    # Refuse accidental replacement of unrelated content; identical reruns are allowed.
    for name, contents in files.items():
        path = args.output / name
        if path.exists() and path.read_text() != contents:
            parser.error(f'{path} 已存在且内容不同，请使用新的输出目录')
    for name, contents in files.items():
        (args.output / name).write_text(contents, encoding='utf-8')
    print(f'生成 {len(rows)} 条合成日志、边界变体与指纹清单：{args.output}')


if __name__ == '__main__':
    main()
