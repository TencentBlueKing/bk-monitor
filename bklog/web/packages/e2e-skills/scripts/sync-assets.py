#!/usr/bin/env python3
"""Import the BKLog self-test corpus without auth state or execution reports."""
import argparse
import hashlib
import json
import re
from pathlib import Path

SECRET = re.compile(r'^(?:authorization|proxy-authorization|cookie|set-cookie|bk_token|access_token|refresh_token|password|passwd|secret|client_secret|api_key|x-cookie-provider-token)$', re.I)
COOKIE = re.compile(r'(?i)(bk_token=)[^;\s"\']+')

def scrub(value, counts):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if SECRET.match(key) and item:
                result[key] = '[REDACTED]'
                counts[0] += 1
            else:
                result[key] = scrub(item, counts)
        return result
    if isinstance(value, list):
        return [scrub(item, counts) for item in value]
    if isinstance(value, str):
        text, n = COOKIE.subn(r'\1[REDACTED]', value)
        counts[0] += n
        # Captured JSON response bodies can themselves be JSON-encoded strings.
        if text.lstrip().startswith(('{', '[')):
            try:
                nested = json.loads(text)
                before = counts[0]
                clean = scrub(nested, counts)
                if counts[0] != before:
                    return json.dumps(clean, ensure_ascii=False)
            except (ValueError, RecursionError):
                pass
        return text
    return value

def digest(data):
    return hashlib.sha256(data).hexdigest()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    web, output = Path(args.web_root).resolve(), Path(args.output).resolve()
    roots = [('.aafe/docs/architecture-chema', 'architecture-chema'), ('.aafe/e2e/specs', 'e2e/specs'), ('tests/ui-ai/cases', 'e2e/cases')]
    files, excluded = [], []
    staged = []
    for source_root, destination in roots:
        base = web / source_root
        if not base.is_dir():
            raise SystemExit('Missing source root: ' + source_root)
        for source in sorted(base.rglob('*')):
            if not source.is_file():
                continue
            relative = source.relative_to(base)
            reason = None
            if source.is_symlink(): reason = 'symlink'
            elif any(x in relative.parts for x in ['node_modules', 'auth', 'web-v1']): reason = 'out-of-scope'
            elif source.name == '.DS_Store': reason = 'os-metadata'
            elif source.suffix in ['.png', '.har']: reason = 'raw-capture-not-distributable'
            elif relative.parts[0] == 'tests' and not re.search(r'\.spec\.(?:js|mjs|ts)$', source.name): reason = 'historical-report-or-runtime-config'
            origin = source.relative_to(web).as_posix()
            if reason:
                excluded.append({'source': origin, 'reason': reason})
                continue
            raw = source.read_bytes()
            clean, redactions = raw, [0]
            if source.suffix == '.json':
                parsed = json.loads(raw)
                cleaned = scrub(parsed, redactions)
                if redactions[0]:
                    clean = (json.dumps(cleaned, ensure_ascii=False, indent=2) + '\n').encode()
            else:
                text, n = COOKIE.subn(r'\1[REDACTED]', raw.decode('utf-8'))
                if n: clean, redactions[0] = text.encode(), n
            dest = (Path(destination) / relative).as_posix()
            entry = {'source': origin, 'path': dest, 'sourceSha256': digest(raw), 'sha256': digest(clean), 'redactions': redactions[0], 'status': 'reference-not-executed'}
            if '.spec.' in source.name:
                entry['skippedUnsupported'] = len(re.findall(rb'skipped unsupported', raw))
            files.append(entry)
            staged.append((output / dest, clean))
    manifest = {'version': 1, 'sourceRoot': 'bklog/web', 'files': files, 'excluded': excluded}
    staged.append((output / 'manifest.json', (json.dumps(manifest, ensure_ascii=False, indent=2)+'\n').encode()))
    # Idempotent, but never overwrite a user-edited installed corpus.
    for dest, data in staged:
        if dest.exists() and dest.read_bytes() != data:
            raise SystemExit('Destination differs; export to a new directory: ' + str(dest))
    for dest, data in staged:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists(): dest.write_bytes(data)
    print(json.dumps({'files': len(files), 'excluded': len(excluded), 'redactions': sum(f['redactions'] for f in files)}, ensure_ascii=False))

if __name__ == '__main__': main()
