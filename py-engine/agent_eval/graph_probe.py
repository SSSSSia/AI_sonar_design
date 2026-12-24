"""Isolated held-out field diagnostic on the running project's scoped KB.

Run from py-engine with python -B -X utf8 -m agent_eval.graph_probe collect.
The input is only probe-plan.json, produced separately. Original cases are never modified.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_eval import graph_scoped as scoped

PLAN = scoped.BASE / 'probe-plan.json'
RESULT = scoped.OUT / 'probe.json'


def collect():
    if RESULT.exists():
        raise FileExistsError(RESULT.name)
    row = scoped.read(PLAN)
    stamp = scoped.sha(PLAN)
    if row['plan']['source'] != 'llm' or row['call'].get('error'):
        raise ValueError('expected a frozen successful planning call')
    cfg = scoped.setup()
    import neo4j
    from agents.a1_requirement.agent import A1Agent
    from ir_contract import validate_ir
    from kb import embeddings
    from knowledge.service import GraphRAGService
    from storage import kb_store, kb_scope, cache
    from storage.neo4j_store import Neo4jStore, VECTOR_INDEX_NAME
    from worker.tasks import _probe_queries

    ir0 = {'raw_text': row['brief']}
    probes = _probe_queries(ir0)
    planner = SimpleNamespace(chat=lambda *args, **kwargs: row['call']['answer'])
    asked = []
    with neo4j.GraphDatabase.driver(cfg.NEO4J_URI, auth=(cfg.NEO4J_USER,cfg.NEO4J_PASSWORD),
                                    connection_timeout=4, connection_acquisition_timeout=8) as driver:
        with driver.session(default_access_mode='READ') as session:
            online = bool(session.run("SHOW INDEXES YIELD name,state WHERE name=$n AND state='ONLINE' RETURN name",
                                      n=VECTOR_INDEX_NAME).data())
        # Use the same projection, corpus, scope rules and read-only adapters as graph_scoped.collect.
        with scoped.cpu_client() as (client, digest):
            embed = scoped.Embeddings(client)
            inputs = probes + row['plan']['sub_queries']
            for i in range(0, len(inputs), 8):
                embed(inputs[i:i+8])
            with (patch('knowledge.service._load_sdk', return_value=None),
                  patch.object(embeddings, 'embed_texts', embed),
                  patch.object(Neo4jStore, '_get_driver', lambda s:driver),
                  patch.object(Neo4jStore, 'ensure_vector_index', lambda *a, **kw:online),
                  patch.object(cache, 'get_json', return_value=None),
                  patch.object(cache, 'set_json', return_value=None)):
                svc = GraphRAGService(enable_kb_levels=True)
                selection = svc.route_bases(probes)
                picked = [b['kb_id'] for b in selection['bases'] if b['selected']]
                if not picked:
                    raise RuntimeError('no scoped KB')
                docs = set(kb_scope.resolve_doc_ids(picked))

                def batch(queries, scope):
                    if scope != picked or not scope:
                        raise RuntimeError('scope mismatch')
                    result = svc.query_batch(queries, kb_ids=scope)
                    for q, r in zip(queries, result, strict=True):
                        asked.append(dict(query=q, level=r.level, degraded=r.degraded_from,
                                          paths=[h.get('paths') for h in r.hits],
                                          graph_hits=sum(h.get('kind')=='graph' for h in r.hits)))
                    return result

                ir1 = A1Agent(planner, kb_batch=batch, max_workers=1).run(ir0, kb_ids=picked)
                ir1['kb_selection'] = selection
                validate_ir('IR1', ir1)
    if ir1['sub_queries'] != row['plan']['sub_queries'] or scoped.sha(PLAN) != stamp:
        raise RuntimeError('plan mismatch')
    # Compare source locations only after the A1 run. No known document, passage or value was a search seed.
    valid = {(c['doc_id'],c['location'],c['text'].strip()[:2000])
             for c in kb_store.all_indexed_chunks() if c['doc_id'] in docs}
    for item in ir1['retrieved_context']:
        if item.get('kind') != 'graph' and (item['doc_id'],item['location'],item['snippet']) not in valid:
            raise RuntimeError('retained source does not match a scoped document')
    results = scoped.stats(ir1)
    if results['lookups'] != len(asked):
        raise RuntimeError('incomplete trace')
    scoped.save(RESULT,dict(case='probe', ir1=ir1, queries=asked, stats=results,
                            probe_count=len(probes)*len(selection['bases']), plan_sha256=stamp,
                            model=scoped.MODEL, digest=digest, cpu=True, graph_index=online))
    verify()


def verify():
    rec = scoped.read(RESULT)
    if (rec['plan_sha256'] != scoped.sha(PLAN) or rec['stats'] != scoped.stats(rec['ir1'])
            or rec['ir1']['sub_queries'] != scoped.read(PLAN)['plan']['sub_queries']
            or [(a['query'],a['level']) for t in rec['ir1']['retrieval_trace'] for a in t['attempts']]
                != [(r['query'],r['level']) for r in rec['queries']]):
        raise ValueError('probe verification failed')
    print('probe', rec['stats'], 'route_probes', rec['probe_count'], 'sha256', scoped.sha(RESULT))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['collect','verify'])
    try:
        {'collect':collect,'verify':verify}[parser.parse_args().action]()
    except Exception as exc:
        import traceback
        print(type(exc).__name__,[(Path(t.filename).name,t.lineno,t.name) for t in traceback.extract_tb(exc.__traceback__)][-5:])
        raise SystemExit(1) from None
