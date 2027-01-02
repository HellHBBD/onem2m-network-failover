"""Reproduce the published statistics from the files in this folder.

Run it from anywhere, with requirements-dev.txt installed:
    python results/formal-793c777/verification/reproduce.py

It checks SHA256SUMS, runs the project's analysis tools on the sanitized inputs, compares their
output with the stored reports, and checks that the CSV files hold the same values. It writes
only to a temporary folder. verification/recalc.py is separate: it needs the private raw records.
"""
import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parents[1]
TOOLS = HERE.parents[1] / 'tests' / 'integration'
failures = []


def check(name, ok):
    print('PASS' if ok else 'FAIL', name)
    if not ok:
        failures.append(name)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def rows(name):
    with open(HERE / 'data' / name, encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


def equal(text, value):
    return text == '' if value is None else float(text) == float(value)


def tool(name, *args):
    subprocess.run([sys.executable, str(TOOLS / name), *map(str, args)], check=True, stdout=subprocess.DEVNULL)


listed = dict(reversed(line.split('  ', 1)) for line in (HERE / 'SHA256SUMS').read_text().splitlines())
present = {p.relative_to(HERE).as_posix() for p in HERE.rglob('*') if p.is_file() and '__pycache__' not in p.parts}
check('SHA256SUMS lists every file', set(listed) == present - {'SHA256SUMS'})
check('file checksums', all((HERE / n).is_file() and sha256((HERE / n).read_bytes()).hexdigest() == h
                            for n, h in listed.items()))

with TemporaryDirectory() as folder:
    out, e1 = Path(folder), HERE / 'e1'
    tool('analysis.py', '--dataset', e1 / 'dataset.json', '--device', e1 / 'evidence/device.jsonl', '--controller',
         e1 / 'evidence/controller.jsonl', '--evidence', e1 / 'evidence/evidence.json', '--out-dir', out / 'e1')
    for name in ('trials.json', 'report.md', 'comparison.svg', 'measurements-raw.jsonl', 'analysis-inputs.json'):
        check(f'E1 {name}', (out / 'e1' / name).read_bytes() == (e1 / 'report' / name).read_bytes())
    new, stored = load(out / 'e1/aggregate.json'), load(e1 / 'report/aggregate.json')
    new.pop('inputs'), stored.pop('inputs')  # only the name of the dataset file differs
    check('E1 aggregate.json', new == stored)
    for name in ('e2', 'e3'):
        tool('supplementary.py', '--dataset', HERE / name / 'dataset.json', '--evidence-dir', HERE / name / 'evidence',
             '--out-dir', out / name)
        for file in ('supplementary.json', 'report.md'):
            check(f'{name.upper()} {file}', (out / name / file).read_bytes() == (HERE / name / 'report' / file).read_bytes())

groups = {**{mode: group['metrics'] for mode, group in stored['conditions'].items()},
          'paired_notification_minus_polling': stored['paired_notification_minus_polling']}
check('data/e1-aggregate.csv', all(equal(row[key], groups[row['group']][row['metric']][key])
      for row in rows('e1-aggregate.csv') for key in row if key not in ('group', 'metric')))
trials = {trial['trial_id']: trial for trial in load(HERE / 'e1/report/trials.json')['trials']}
check('data/e1-per-trial.csv', all(row['outcome'] == trials[row['trial_id']]['outcome']
      and equal(row['http_count'], trials[row['trial_id']]['http']['count'])
      and all(equal(row[key], trials[row['trial_id']]['metrics'][key]['value']) for key in row if key.endswith('_ms'))
      for row in rows('e1-per-trial.csv')) and len(rows('e1-per-trial.csv')) == 40)
commands = {c['command_id']: c for name in ('e2', 'e3') for s in load(HERE / name / 'report/supplementary.json')['sequences']
            for c in s['commands']}
switches = rows('e2-e3-per-switch.csv')
check('data/e2-e3-per-switch.csv', len(switches) == len(commands) == 25 and all(
      equal(row['confirmation_ms'], commands[row['command_id']]['confirmation_ms']['value'])
      and equal(row['fault_or_recovery_to_confirmation_ms'], commands[row['command_id']]['onset_to_confirmation_ms']['value'])
      for row in switches))
admitted = [trial for name in ('e1', 'e2', 'e3') for trial in load(HERE / name / 'dataset.json')['trials']]
check('data/admissions.csv, 55 trials', [row['run_id'] for row in rows('admissions.csv')] == [t['run_id'] for t in admitted]
      and len(admitted) == 55)
declared = all(load(HERE / n / 'declared-schedule.json')['schedule'] == load(HERE / n / 'dataset.json')['schedule']
               for n in ('e1', 'e2', 'e3'))
check('declared schedules', declared)
print(f'{len(failures)} failure(s)')
sys.exit(bool(failures))
