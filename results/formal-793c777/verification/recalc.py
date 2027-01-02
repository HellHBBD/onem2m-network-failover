"""Independent recalculation from the captured raw records. Standard library only.

It does not import the project's analysis code. It reads the dataset and its .records folder
(paired) or the dataset and records (supplementary), rebuilds the reported values, and compares
them with the generated reports. Every mismatch is listed; the exit status is 1 if there is one.

  python -I recalc.py paired DATASET REPORT_DIR
  python -I recalc.py supplementary DATASET REPORT_DIR
"""
import hashlib
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


def jl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def ms(stamp):
    d = datetime.strptime(stamp.replace('Z', '+0000'), '%Y-%m-%dT%H:%M:%S.%f%z')
    return round(d.timestamp() * 1000)


def st(values):
    v = sorted(values)
    n = len(v)
    if not n:
        return dict(n=0, mean=None, median=None, p95=None, sample_stdev=None, min=None, max=None)
    m = math.fsum(v) / n
    med = v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2
    sd = math.sqrt(math.fsum((x - m) ** 2 for x in v) / (n - 1)) if n > 1 else None
    return dict(n=n, mean=m, median=med, p95=v[math.ceil(0.95 * n) - 1], sample_stdev=sd, min=v[0], max=v[-1])


bad, checked = [], 0


def same(what, mine, theirs):
    global checked
    checked += 1
    ok = (mine is None and theirs is None) or (mine is not None and theirs is not None and
          (mine == theirs if not isinstance(mine, float) else math.isclose(mine, theirs, rel_tol=1e-9, abs_tol=1e-9)))
    if not ok:
        bad.append(f'{what}: recalculated {mine!r}, reported {theirs!r}')


def same_stats(what, mine, theirs):
    for key, value in mine.items():
        same(f'{what}.{key}', value, theirs[key])


def verify_hashes(dataset, folder):
    count = 0
    for t in dataset['trials']:
        for row in t['raw_records']['logs'].values():
            data = (folder / t['trial_id'] / row['file']).read_bytes()
            if hashlib.sha256(data).hexdigest() != row['sha256'] or len(data) != row['bytes']:
                bad.append(f"{t['trial_id']}/{row['file']}: hash mismatch")
            count += 1
    return count


def window(t, at):
    return t['admitted_at_ms'] <= at < t['window_end_ms']


def load(folder, t):
    base = folder / t['trial_id']
    rows = [r for name in ('device.jsonl', 'controller.jsonl') for r in jl(base / name)
            if r['run_id'] == t['run_id'] and window(t, r['timestamp_ms'])]
    return base, rows


def cse_requests(base, t):
    """Notification POSTs that OM2M's HTTP client logged in the window, by route."""
    out, at = [], None
    for line in (base / 'log.out').read_text(errors='replace').splitlines():
        m = re.search(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3})', line)
        if m:
            at = round(datetime.strptime(m[1], '%Y-%m-%d %H:%M:%S,%f').replace(tzinfo=timezone.utc).timestamp() * 1000)
        m = re.match(r'Request to be send: POST https?://[^/]+(/\S*) HTTP', line)
        if m and window(t, at):
            out.append(m[1])
    return out


def paired(dataset, folder, report):
    trials = {t['trial_id']: t for t in json.loads((report / 'trials.json').read_text())['trials']}
    agg = json.loads((report / 'aggregate.json').read_text())
    mine = {}
    for t in dataset['trials']:
        base, rows = load(folder, t)
        first = lambda stage, **kw: min((r for r in rows if r['stage'] == stage and all(r[k] == v for k, v in kw.items())),
                                        key=lambda r: r['timestamp_ms'], default=None)
        gap = lambda a, b: b['timestamp_ms'] - a['timestamp_ms'] if a and b else None
        fault, sent, conf = first('FAULT_INJECTED'), first('COMMAND_SENT'), first('CONTROL_CONFIRMED')
        event = fault and fault['event_id']
        detect = min((r for r in rows if fault and r['stage'] == 'FAULT_DETECTED' and r['timestamp_ms'] >= fault['timestamp_ms']),
                     key=lambda r: r['timestamp_ms'], default=None)
        v = {'acquisition_ms': gap(first('TELEMETRY_SENT', event_id=event), first('TELEMETRY_ACQUIRED', event_id=event)),
             'detection_ms': gap(fault, detect), 'confirmation_ms': gap(sent, conf), 'fault_to_confirmation_ms': gap(fault, conf)}
        timely = bool(conf) and not any(r['stage'] == 'CONTROL_TIMEOUT' for r in rows) and v['confirmation_ms'] <= 5000 \
            and sum(e['type'] == 'ACK' for e in t['controller_events']['items']) == 1
        v['timely_confirmation_ms'] = v['confirmation_ms'] if timely else None
        attempts = {r['attempt_id']: r for name in ('device', 'controller') for r in jl(base / f'attempts-{name}.jsonl')
                    if r['run_id'] == t['run_id'] and window(t, r['started_at_ms'])}
        cse = cse_requests(base, t)
        injected = sum(r['class'] == 'fault_injection' and r['scope'] == 'trial' for r in t['runner_http_attempts'])
        v['http_count'] = len(attempts) + len(cse) + injected
        mine[t['trial_id']] = {**v, 'timely': timely, 'pair': t['pair_id'], 'mode': t['condition'],
                               'commands': len({r['command_id'] for r in rows if r['stage'] == 'COMMAND_SENT'})}
        r = trials[t['trial_id']]
        same(f"{t['trial_id']}.outcome", 'timely_success' if timely else 'other', r['outcome'] if r['outcome'] == 'timely_success' else 'other')
        for key, value in v.items():
            same(f"{t['trial_id']}.{key}", value, r['http']['count'] if key == 'http_count' else r['metrics'][key]['value'])
    summary = {}
    for mode in ('polling', 'notification'):
        group = [m for m in mine.values() if m['mode'] == mode]
        same(f'{mode}.timely', sum(m['timely'] for m in group), agg['conditions'][mode]['outcomes']['timely_success'])
        same(f'{mode}.admitted', len(group), agg['conditions'][mode]['admitted'])
        summary[mode] = {'admitted': len(group), 'timely': sum(m['timely'] for m in group),
                         'trials_with_exactly_one_command': sum(m['commands'] == 1 for m in group)}
        for key in v:
            s = summary[mode][key] = st([m[key] for m in group if m[key] is not None])
            same_stats(f'{mode}.{key}', s, agg['conditions'][mode]['metrics'][key])
    pairs = {}
    for m in mine.values():
        pairs.setdefault(m['pair'], {})[m['mode']] = m
    summary['paired'] = {}
    for key in v:
        d = [p['notification'][key] - p['polling'][key] for p in pairs.values() if len(p) == 2
             and p['notification'][key] is not None and p['polling'][key] is not None]
        s = summary['paired'][key] = st(d)
        s['notification_lower'], s['equal'], s['polling_lower'] = sum(x < 0 for x in d), sum(x == 0 for x in d), sum(x > 0 for x in d)
        same_stats(f'paired.{key}', {k: s[k] for k in ('n', 'mean', 'median', 'p95', 'sample_stdev', 'min', 'max')},
                   agg['paired_notification_minus_polling'][key])
    return summary


def supplementary(dataset, folder, report):
    rep = json.loads((report / 'supplementary.json').read_text())
    seq = {s['trial_id']: s for s in rep['sequences']}
    expected = {'A_B_A': [('A', 'B', 0), ('B', 'A', 2)], 'BLOCKED_RECOVERY': [('A', 'B', 1)]}[dataset['protocol']['script']]
    collected, details = {f'{a}->{b}': {'confirmation_ms': [], 'onset_to_confirmation_ms': []} for a, b, _ in expected}, []
    for t in dataset['trials']:
        _, rows = load(folder, t)
        sends = sorted((r for r in rows if r['stage'] == 'COMMAND_SENT'), key=lambda r: r['timestamp_ms'])
        ok = len(sends) == len(expected) and len({r['command_id'] for r in sends}) == len(sends) \
            and len(t['steps']) == len(dataset['protocol']['steps'])
        tele = sorted((ms(r['timestamp']), r['active_path']) for r in t['telemetry'] if window(t, ms(r['timestamp'])))
        path = []
        for _, active in tele:
            if not path or path[-1] != active:
                path.append(active)
        ok = ok and path == ['A'] + [b for _, b, _ in expected]
        cmds = []
        for i, (send, (a, b, step)) in enumerate(zip(sends, expected)):
            cid = send['command_id']
            conf = [r for r in rows if r['command_id'] == cid and r['stage'] == 'CONTROL_CONFIRMED']
            done = [r for r in rows if r['command_id'] == cid and r['stage'] == 'COMMAND_EXECUTED']
            late = any(r['command_id'] == cid and r['stage'] == 'CONTROL_TIMEOUT' for r in rows)
            acks = sum(e['type'] == 'ACK' and e['command_id'] == cid for e in t['controller_events']['items'])
            good = len(conf) == 1 and [r['outcome'] for r in done] == ['OK'] and not late and acks == 1
            ok = ok and good
            applied = ms(t['steps'][step]['applied_at'])
            onset = applied if t['steps'][step]['scenario'].startswith('RECOVER') else min(
                (r['timestamp_ms'] for r in rows if r['stage'] == 'FAULT_INJECTED' and r['timestamp_ms'] >= applied), default=None)
            c = conf[0]['timestamp_ms'] - send['timestamp_ms'] if conf else None
            o = conf[0]['timestamp_ms'] - onset if conf and onset else None
            if c is not None:
                collected[f'{a}->{b}']['confirmation_ms'].append(c)
                collected[f'{a}->{b}']['onset_to_confirmation_ms'].append(o)
            r = seq[t['trial_id']]['commands'][i]
            same(f"{t['trial_id']}.{a}->{b}.confirmation", c, r['confirmation_ms']['value'])
            same(f"{t['trial_id']}.{a}->{b}.onset", o, r['onset_to_confirmation_ms']['value'])
            cmds.append({'command_id': cid, 'direction': f'{a}->{b}', 'confirmed': good, 'confirmation_ms': c, 'onset_to_confirmation_ms': o})
        d = {'trial_id': t['trial_id'], 'run_id': t['run_id'], 'path_sequence': path, 'commands': cmds, 'ok': ok}
        if dataset['protocol']['script'] == 'BLOCKED_RECOVERY':
            faulted, recovered = ms(t['steps'][0]['applied_at']), ms(t['steps'][1]['applied_at'])
            blocked = [ms(e['timestamp']) for e in t['controller_events']['items'] if e['type'] == 'ALARM'
                       and faulted <= ms(e['timestamp']) < recovered and 'persistently abnormal' in e['message']]
            during = sum(r['timestamp_ms'] < recovered for r in sends)
            d.update(blocked_alarm_after_fault_ms=blocked[0] - faulted if blocked else None,
                     blocked_alarm_to_recovery_ms=recovered - blocked[0] if blocked else None, commands_while_blocked=during,
                     recovery_to_command_ms=sends[0]['timestamp_ms'] - recovered if sends else None)
            d['ok'] = ok = ok and bool(blocked) and during == 0
        same(f"{t['trial_id']}.verified", ok, seq[t['trial_id']]['verified'])
        details.append(d)
    summary = {'admitted': len(details), 'verified': sum(d['ok'] for d in details), 'directions': {}, 'runs': details}
    same('admitted', summary['admitted'], rep['admitted'])
    same('verified', summary['verified'], rep['verified'])
    for name, values in collected.items():
        summary['directions'][name] = {k: st([x for x in v if x is not None]) for k, v in values.items()}
        for k, s in summary['directions'][name].items():
            same_stats(f'{name}.{k}', s, rep['directions'][name][k])
    return summary


kind, path, report = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
data = json.loads(path.read_text())
records = path.with_name(path.stem + '.records')
hashes = verify_hashes(data, records)
result = {'paired': paired, 'supplementary': supplementary}[kind](data, records, report)
print(json.dumps({'experiment_id': data['experiment_id'], 'raw_files_hash_verified': hashes,
                  'values_compared': checked, 'mismatches': bad, 'recalculated': result}, indent=1))
sys.exit(bool(bad))
