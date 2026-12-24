"""Replay frozen A1 plans via the project's local, auto-scoped GraphRAG path."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from agent_eval.local_guard import LocalOllamaBlocked, require_local_ollama

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'output/agent-graphrag'
OUT = BASE / 'scoped'
KEYS = ('array', 'seal', 'dual', 'grid', 'towfish')
MODEL = 'bge-m3:latest'
HOSTS = {'localhost', '127.0.0.1', '::1'}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def save(p, data):
    with p.open('x', encoding='utf8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def read(p):
    return json.loads(p.read_text(encoding='utf8'))


def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        host = args[0] if event == 'socket.getaddrinfo' else args[1][0]
        if host not in HOSTS:
            raise PermissionError('local only')


def setup(*, requires_ollama=True):
    if requires_ollama:
        require_local_ollama()
    # Do not import agents / app_config until the local connection settings are loaded.
    from dotenv import dotenv_values
    vals = dotenv_values(ROOT / '.env', interpolate=False)
    for name, value in vals.items():
        if name.startswith(('POSTGRES_', 'NEO4J_')) or name in ('DATABASE_URL', 'KB_MILVUS_COLLECTION',
                'KB_BM25_ENABLED', 'KB_RETRIEVAL_LEVELS', 'KB_EMBED_DIM'):
            if value is not None:
                os.environ.setdefault(name, value)
    for key in ('KB_RERANK_ENDPOINT','KB_RERANK_MODEL','LLM_BASE_URL','LLM_API_KEY'):
        os.environ[key] = ''
    os.environ.update(NO_PROXY='*', LITELLM_LOCAL_MODEL_COST_MAP='True', OLLAMA_NO_CLOUD='1',
                      PGHOSTADDR='127.0.0.1', PGOPTIONS='-c default_transaction_read_only=on',
                      PGCONNECT_TIMEOUT='5', SONAR_CONTEXT_TOKENS='32768')
    os.environ.pop('SONAR_TOKENIZER_JSON', None)
    os.environ.pop('PGSERVICE', None)
    sys.addaudithook(guard)
    logging.disable(logging.CRITICAL)
    import app_config as cfg
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    for url in [cfg.DATABASE_URL, cfg.NEO4J_URI]:
        if urlsplit(url).hostname not in HOSTS or urlsplit(url).query:
            raise ValueError('expected local databases')
    if urlsplit(cfg.NEO4J_URI).scheme != 'bolt':
        raise ValueError('expected local bolt')
    dsn = cfg.DATABASE_URL.replace('+psycopg','')
    if conninfo_to_dict(dsn)['host'] not in HOSTS:
        raise ValueError('expected local postgres')
    with psycopg.connect(dsn) as conn:
        if conn.info.hostaddr not in HOSTS or conn.execute('SHOW transaction_read_only').fetchone()[0] != 'on':
            raise ValueError('expected local read-only postgres')
    return cfg


@contextmanager
def cpu_client():
    require_local_ollama()
    from agent_eval.live import local_client
    sys.path.insert(0, str(ROOT/'scripts'))
    from eval_agent import isolate_child_processes
    isolate_child_processes()
    home = Path(os.getenv('SONAR_EVAL_OLLAMA', r'D:\Download\Ollama'))
    weights = home / 'ollame_models'
    digest = sha(weights / 'manifests/registry.ollama.ai/library/bge-m3/latest')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    client = local_client(port)
    env = {k:v for k,v in os.environ.items() if k.upper() in (
        'SYSTEMROOT','USERPROFILE','WINDIR','HOME','TEMP','TMP','APPDATA','LOCALAPPDATA','PATH','COMSPEC')}
    env.update(OLLAMA_HOST=f'127.0.0.1:{port}', OLLAMA_MODELS=str(weights),
               OLLAMA_NO_CLOUD='1', OLLAMA_NOPRUNE='1', OLLAMA_NUM_PARALLEL='1',
               CUDA_VISIBLE_DEVICES='-1', ROCR_VISIBLE_DEVICES='-1', GGML_VK_VISIBLE_DEVICES='-1',
               NO_PROXY='*', OLLAMA_CONTEXT_LENGTH='1024')
    proc = subprocess.Popen([str(home / 'ollama.exe'), 'serve'], cwd=home, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(90):
            if proc.poll() is not None:
                raise RuntimeError('embedding service stopped')
            try:
                tags = client('tags')['models']
                break
            except OSError:
                time.sleep(.3)
        else:
            raise TimeoutError('embedding service not ready')
        if not any(m['name']==MODEL and m['digest']==digest for m in tags):
            raise ValueError('missing local BGE-M3')
        yield client, digest
    finally:
        if proc.poll() is None:
            try:
                client('embed',dict(model=MODEL,input=[],keep_alive=0,options={'num_gpu':0}))
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=20)


class Embeddings:
    def __init__(self, client):
        self.client, self.vectors = client, {}

    def __call__(self, texts):
        missing = list(dict.fromkeys(q for q in texts if q not in self.vectors))
        if missing:
            data = self.client('embed', dict(model=MODEL, input=missing, truncate=False, keep_alive='10m',
                                             options=dict(num_gpu=0,num_thread=3)))
            if not any(m.get('name')==MODEL and m.get('size_vram')==0 for m in self.client('ps')['models']):
                raise ValueError('CPU residency not confirmed')
            for q, v in zip(missing,data['embeddings'],strict=True):
                if len(v)!=1024:
                    raise ValueError('unexpected embedding width')
                self.vectors[q]=v
        return [self.vectors[q] for q in texts]


def stats(ir1):
    from agents.retrieval_context import pack_context
    attempts = [a for r in ir1['retrieval_trace'] for a in r['attempts']]
    return dict(bases=sum(b['selected'] for b in ir1['kb_selection']['bases']),
                lookups=len(attempts), levels=dict(Counter(a['level'] for a in attempts)),
                graph_lookups=sum(a['graph_count']>0 for a in attempts),
                doc_lookups=sum(a['document_count']>0 for a in attempts),
                review=sum(t['decision']=='review' for t in ir1['retrieval_trace']),
                kept_graph=sum(r.get('kind')=='graph' for r in ir1['retrieved_context']),
                visible_docs=len(pack_context(ir1).documents))


def collect():
    if any((OUT/(key+'.json')).exists() for key in KEYS) or (OUT/'manifest.json').exists():
        raise FileExistsError('scoped outputs already exist')
    cfg=setup()
    from agents.a1_requirement.agent import A1Agent
    from knowledge.service import GraphRAGService
    from storage import kb_store, kb_scope
    from storage.neo4j_store import Neo4jStore, VECTOR_INDEX_NAME
    from kb import embeddings
    from storage import cache
    from worker.tasks import _probe_queries
    from ir_contract import validate_ir
    import neo4j

    bases=kb_store.list_bases()
    print('indexed per base', [r['indexed'] for r in bases],flush=True)
    if not bases:
        raise RuntimeError('no assigned knowledge bases')
    chunks=kb_store.all_indexed_chunks()
    chunk_refs={(c['doc_id'],c['location'],c['text'].strip()[:2000]) for c in chunks}
    print('indexed chunks', len(chunks), flush=True)
    with neo4j.GraphDatabase.driver(cfg.NEO4J_URI, auth=(cfg.NEO4J_USER,cfg.NEO4J_PASSWORD),
                                    connection_timeout=4, connection_acquisition_timeout=8) as driver:
        with driver.session(default_access_mode='READ') as session:
            online=bool(session.run("SHOW INDEXES YIELD name,state WHERE name=$n AND state='ONLINE' RETURN name",
                                    n=VECTOR_INDEX_NAME).data())
            num_entities=session.run('MATCH (n) WHERE n.key IS NOT NULL RETURN count(n) AS n').single()['n']
        print('entities', num_entities,'vector-index', online, flush=True)
        planned={}
        for key in KEYS:
            row=read(BASE/(key+'-plan.json'))
            planned[key]=(row, _probe_queries({'raw_text':row['brief']}))
        records={}
        with cpu_client() as (client,digest):
            embed=Embeddings(client)
            texts=[q for row,probes in planned.values() for q in probes+row['plan']['sub_queries']]
            for i in range(0,len(texts),8):
                embed(texts[i:i+8])
            print('CPU queries ready',len(embed.vectors),flush=True)
            # In the scoped path sdk is never eligible. Skip its import, never allow a fallback to unscoped.
            # ensure_vector_index normally issues CREATE IF NOT EXISTS, use the read-only SHOW result.
            with (patch('knowledge.service._load_sdk',return_value=None),
                  patch.object(embeddings,'embed_texts',embed),
                  patch.object(Neo4jStore,'_get_driver',lambda s:driver),
                  patch.object(Neo4jStore,'ensure_vector_index',lambda *a,**kw:online),
                  patch.object(cache,'get_json',return_value=None), patch.object(cache,'set_json',return_value=None)):
                svc=GraphRAGService(enable_kb_levels=True)
                for key,(row,probes) in planned.items():
                    selection=svc.route_bases(probes)
                    picked=[b['kb_id'] for b in selection['bases'] if b['selected']]
                    if not picked:
                        raise RuntimeError('would expand scope')
                    docs=set(kb_scope.resolve_doc_ids(picked))
                    asked=[]
                    def batch(queries,scope):
                        if not scope or scope!=picked:
                            raise RuntimeError('scope mismatch')
                        result=svc.query_batch(queries,kb_ids=scope)
                        for q,r in zip(queries,result,strict=True):
                            asked.append(dict(query=q,level=r.level,degraded=r.degraded_from,
                                              paths=[h.get('paths') for h in r.hits],
                                              graph_hits=sum(h.get('kind')=='graph' for h in r.hits)))
                        return result
                    planner=SimpleNamespace(chat=lambda *a,**kw:row['call']['answer'])
                    ir1=A1Agent(planner,kb_batch=batch,max_workers=1).run(dict(raw_text=row['brief']),kb_ids=picked)
                    ir1['kb_selection']=selection
                    validate_ir('IR1',ir1)
                    if ir1['sub_queries']!=row['plan']['sub_queries']:
                        raise RuntimeError('plan mismatch')
                    for item in ir1['retrieved_context']:
                        if item.get('kind')=='graph':
                            continue
                        if item['doc_id'] not in docs or (item['doc_id'],item['location'],item['snippet']) not in chunk_refs:
                            raise RuntimeError('document outside scope or does not match frozen PG chunk')
                    results=stats(ir1)
                    if results['lookups']!=len(asked):
                        raise RuntimeError('lookup error')
                    print(key,results,flush=True)
                    records[key]=dict(case=key,ir1=ir1,queries=asked,stats=results,
                                      probe_count=len(probes)*len(bases),plan_sha256=sha(BASE/(key+'-plan.json')))
    OUT.mkdir(exist_ok=True)
    files={}
    for key,record in records.items():
        path=OUT/(key+'.json')
        save(path,record)
        files[key]=sha(path)
    save(OUT/'manifest.json',dict(files=files,model=MODEL,digest=digest,cpu=True,graph_index=online,
                                   entities=num_entities,indexed_chunks=len(chunks),bases=len(bases),
                                   distinct_embeddings=len(embed.vectors),bm25_enabled=svc.bm25_enabled))
    with (OUT/'复算.md').open('x',encoding='utf8') as f:
        f.write("""# 实际选库路径复核

在 py-engine 下运行 python -B -X utf8 -m agent_eval.graph_scoped verify。仅校验五份已保存的查询计划与 A1 输出哈希，重新计算统计，离线执行。需要已有的 output/agent-graphrag 原始计划及 scoped 文件。IR1 含原文，限本机保管。

collect 在没有既有回件时执行一次。使用原五份计划与各自需求，按 worker 的需求探测函数、route_bases 和 A1Agent 执行，逐题自动选择当前数据库中的库。用串行调用便于逐次记录。取证时核对原文对应的文档、位置、快照内容及选库归属。正式路径的范围限制要求跳过 Microsoft 全局 SDK，使用 Neo4j、pgvector 和 BM25，路径按实际命中记录。

仅在本地运行。PG 连接采用只读事务，Neo4j 向量索引仅检查是否已有，禁用 Redis 读写和第三方重排，查询嵌入改为独立 CPU Ollama BGE-M3。未改写既有文档向量。本次没有发送会话消息或提交审批。图线索只计实际返回到 A1 的 graph 命中。visible_docs 统计 A2 取值包内可定位原文数。
""")
    verify()


def coverage():
    """Document availability, based on literal units; do not treat these as verified values."""
    import re
    setup(requires_ollama=False)
    from storage import kb_store,kb_scope
    from agents.retrieval_context import pack_context
    scope=set(kb_scope.resolve_doc_ids([str(b['id']) for b in kb_store.list_bases()]))
    chunks=[r for r in kb_store.all_indexed_chunks() if r['doc_id'] in scope]
    ids={r['doc_id'] for r in chunks}
    texts=[r['text'] for r in chunks]
    cases=[read(OUT/(key+'.json')) for key in KEYS]
    snippets=[i['snippet'] for case in cases for i in pack_context(case['ir1']).documents]
    patterns={'r7_5':r'7\.5\s*(?:mm|毫米)', 'len80':r'(?<![\d.])80\s*(?:mm|毫米)',
              'sheath':'外护套','hydrophone':'水听器',
              'direct_size':r'(?:半径|长度|外径)[\s：:为]*\d+(?:\.\d+)?\s*(?:mm|毫米)'}
    def counts(rows):
        result={name:sum(bool(re.search(pattern,x,re.I)) for x in rows) for name,pattern in patterns.items()}
        result['cooccurrence']=sum(all(re.search(patterns[k],x,re.I) for k in ('r7_5','len80','hydrophone'))
                                    for x in rows)
        return dict(count=len(rows),**result)
    result=dict(indexed_docs=len(ids),indexed_chunks=counts(texts),visible_document_occurrences=counts(snippets),
                same_filename=sum(d['filename']=='towed_array_cad_knowledge.txt'
                                  for d in kb_store.list_documents(limit=2000) if d['doc_id'] in ids),
                route_probes=sum(case['probe_count'] for case in cases),
                lookups=sum(case['stats']['lookups'] for case in cases),
                patterns=patterns)
    path=OUT/'coverage.json'
    if not path.exists():
        save(path,result)
    elif read(path)!=result:
        raise ValueError('document coverage changed')
    print('document coverage checked',result['indexed_docs'],len(texts),len(snippets))


def verify():
    manifest=read(OUT/'manifest.json')
    for key in KEYS:
        path=OUT/(key+'.json')
        r=read(path)
        if (sha(path)!=manifest['files'][key] or sha(BASE/(key+'-plan.json'))!=r['plan_sha256']
                or stats(r['ir1'])!=r['stats']):
            raise ValueError('verification failed: '+key)
        print(key,r['stats'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['collect','verify','coverage'])
    action=parser.parse_args().action
    try:
        {'collect':collect,'verify':verify,'coverage':coverage}[action]()
    except LocalOllamaBlocked as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        import traceback
        print(type(exc).__name__,[(Path(t.filename).name,t.lineno,t.name) for t in traceback.extract_tb(exc.__traceback__)][-5:])
        raise SystemExit(1) from None
