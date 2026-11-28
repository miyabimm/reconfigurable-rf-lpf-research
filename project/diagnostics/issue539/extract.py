#!/usr/bin/env python3
"""Recover first local-run-boundary hits from immutable #529 evidence; no RF."""
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'src'))
from lpf.search.storage import vector_sha

COMMIT = '0f7b1097217f913cfbaaf77b4fb1c0ddbad88bd3'
PREFIX = 'project/diagnostics/issue529/'
RAW = Path('/home/user/src/issue529-persistent-raw/stage2')
SEEDS = [2008, 2009, 2031, 2015, 2025, 2038, 2001, 2037]
THRESHOLDS = [.03, .05, .075, .10, .15, .20]
LIMITS = [20000, 40000, 60000, 85000]

def blob(name):
    return subprocess.check_output(['git', 'show', f'{COMMIT}:{PREFIX}{name}'], cwd=ROOT)
def digest(data): return hashlib.sha256(data).hexdigest()
def load(path): return json.loads(path.read_bytes())

def main():
    out = OUT / 'arrivals.json'
    assert not out.exists()
    compressed = blob('stage2-audit.json.gz')
    audit = json.loads(gzip.decompress(compressed))
    compact = json.loads(blob('compact-results.json'))
    starts = json.loads(blob('stage2-inputs/starts.json'))
    bounds = json.loads(blob('stage2-inputs/bounds.json'))
    other = load(ROOT / 'project/diagnostics/issue535/results.json')['conditions']['A']['rows']
    assert compact['1']['ranking'][:8] == SEEDS == [r['seed'] for r in audit['rows']]
    assert audit['rf_profile']['effective_sha256'] == 'd50e6c9fef3e41b8258c00cbd14436a3bcb1d84444d50cf4a445ccf5d288e417'
    assert len(bounds) == 25 and bounds[:4] == [[0.4, 27.0]] * 4 and bounds[4:7] == [[0.1, 10.0]] * 3
    assert digest((RAW/'run.json').read_bytes()) == audit['run_sha256']
    rows = []
    for row, a in zip(audit['rows'], other, strict=True):
        seed, job = row['seed'], row['job_id']
        assert seed == a['seed']
        result = load(RAW/job/'result.json')
        for filename, meta in row['raw'].items():
            raw = (RAW/job/filename).read_bytes()
            assert len(raw) == meta['bytes'] and digest(raw) == meta['sha256'], (job, filename)
        cr = next(r for r in compact['2']['rows'] if r['seed'] == seed)
        assert result['initial_vector_sha256'] == row['initial_sha256'] == cr['initial_sha256'] == starts[str(seed)]['baseline']['vector_sha256']
        assert result['initial_vector'] == starts[str(seed)]['baseline']['vector']
        assert vector_sha(result['initial_vector']) == row['initial_sha256']
        step = result['steps'][0]
        assert step['local_run_details'] == row['local_run_details']
        assert step['forward_count'] == 85000 and row['actual']['rf_forwards'] == 85001
        assert row['final_vector'] == cr['final_vector'] == step['solver_result']['x']
        assert row['final_sha256'] == cr['final_sha256'] == vector_sha(row['final_vector'])
        assert row['search_J_db2'] == cr['search_J_db2'] == step['solver_result']['objective']
        best, count, observations, hits = None, 0, [], {}
        for i, run in enumerate(row['local_run_details']):
            assert i == run['run_index'] and run['sensitivity_evaluations'] > 0
            for field in ('best_vector', 'final_vector', 'start_vector', 'initial_evaluated_vector'):
                assert vector_sha(run[field]) == run[field + '_sha256']
            count += run['sensitivity_evaluations']
            if best is None or run['best_objective'] < best['best_objective']:
                best = run
            obs = {'forward': count, 'run_index': i, 'best_objective': best['best_objective'], 'best_vector_sha256': best['best_vector_sha256']}
            observations.append(obs)
            for threshold in THRESHOLDS:
                if str(threshold) not in hits and best['best_objective'] <= threshold:
                    hits[str(threshold)] = dict(obs, best_vector=best['best_vector'])
        assert count == 85000 and best['best_vector'] == row['final_vector'] and best['best_objective'] == row['search_J_db2']
        if seed in (2025, 2001):
            h = hits['0.05']
            assert h['forward'] == {2025: 9211, 2001: 14672}[seed] and h['best_vector_sha256'] == row['final_sha256']
        # Compare complete local runs completed by 20k, not a truncated run at 20k.
        aobs = a['local_observations']
        for obs in observations:
            if obs['forward'] < 20000:
                old = aobs[obs['run_index']]
                assert (obs['forward'], obs['best_objective'], obs['best_vector_sha256']) == (old['forward_count'], old['cumulative_best'], old['run']['best_vector_sha256'] if old['run']['best_objective'] == old['cumulative_best'] else obs['best_vector_sha256'])
        h535 = next((o for o in aobs if o['forward_count'] <= 20000 and o['cumulative_best'] <= .05), None)
        h529 = hits.get('0.05')
        assert (h535 is None) == (h529 is None or h529['forward'] > 20000)
        if h535: assert (h535['forward_count'], h535['cumulative_best']) == (h529['forward'], h529['best_objective'])
        rows.append({'seed':seed, 'job_id':job, 'initial_sha256':row['initial_sha256'], 'final_sha256':row['final_sha256'], 'receipt_sha256':row['receipt_sha256'], 'local_run_count':len(observations), 'hits':hits, 'observations':observations})
    table = {str(t): {str(limit): {'count':sum(1 for r in rows if str(t) in r['hits'] and r['hits'][str(t)]['forward'] <= limit), 'forwards':{str(r['seed']):r['hits'][str(t)]['forward'] for r in rows if str(t) in r['hits'] and r['hits'][str(t)]['forward'] <= limit}} for limit in LIMITS} for t in THRESHOLDS}
    report = {'source_commit':COMMIT, 'audit_blob_git':subprocess.check_output(['git','rev-parse',f'{COMMIT}:{PREFIX}stage2-audit.json.gz'],cwd=ROOT,text=True).strip(), 'audit_gzip_sha256':digest(compressed), 'audit_json_sha256':digest(gzip.decompress(compressed)), 'raw_directory':str(RAW), 'rf_profile':audit['rf_profile'], 'rows':rows, 'thresholds_by_budget':table, 'notes':['local-run boundaries only; strict less-than cumulative best, ties first', 'observed prefixes of 85k trajectories, not runs with changed budgets', '#535 A complete run boundaries before 20k and 0.05 arrivals compared; last budget-truncated run excluded from prefix comparison']}
    out.write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')
    print('PASS arrivals:', [(r['seed'], r['hits'].get('0.05', {}).get('forward')) for r in rows])
if __name__ == '__main__': main()
