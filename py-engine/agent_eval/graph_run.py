"""Local GraphRAG experiment for the bundled manual only. No remote models or business DB."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as Obj

from . import live, report, dimensions
from agents.a1_requirement.agent import A1Agent
from agents.a2_scheme.agent import A2Agent
from knowledge.service import RetrievalResult
from knowledge.graphrag_sources import source_hits

ROOT = live.ROOT
KB = ROOT / 'py-engine/knowledge/kb'
from agents.a2_scheme import agent, evidence, prompts
SOURCE_FILES = {p.__name__:live.sha(Path(p.__file__).read_bytes()) for p in (agent,evidence,prompts)}
OUT = ROOT / 'output/agent-graphrag'
PROMPT = KB / 'prompts/local_search_system_prompt.txt'
BGE = 'bge-m3:latest'
GRAPH_LIMIT = 160
WINDOW = 8900  # GraphRAG budget in Unicode characters. Ollama reports actual tokens separately.


def save(path, data):
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


class CharBudget:
    """Use a local character budget; do not download tiktoken vocabularies."""
    @staticmethod
    def num_tokens(text):
        return len(text)

    @staticmethod
    def encode(text):
        return list(text)


class LocalGraph:
    """GraphRAG 3.2 local search over the actual project index, with two local inference adapters."""
    def __init__(self, client):
        import pandas as pd
        import lance
        import numpy as np
        from graphrag.query import indexer_adapters as readers
        from graphrag.query.structured_search.local_search.mixed_context import LocalSearchMixedContext
        from graphrag.query.structured_search.local_search.search import LocalSearch

        self.client = client
        self.seen = {}
        root = KB / 'output'
        def table(name):
            return pd.read_parquet(root / (name + '.parquet'))
        docs = table('documents')
        assert list(docs.title) == [Path(live.KB).name]
        assert docs.text.iloc[0].replace('\r\n','\n') == (ROOT / live.KB).read_text('utf8')
        assert all(text in docs.text.iloc[0] for text in table('text_units').text)
        communities = table('communities')
        entities = readers.read_indexer_entities(table('entities'), communities, 2)
        self.vectors = lance.dataset(str(root / 'lancedb/entity_description.lance'))
        assert self.vectors.count_rows() == len(table('entities'))
        print('entities after community filter', len(entities),flush=True)
        self.np = np
        self.by_id = {e.id: e.title for e in entities}
        tok = CharBudget()
        builder = LocalSearchMixedContext(
            entities=entities, entity_text_embeddings=self, text_embedder=self, tokenizer=tok,
            relationships=readers.read_indexer_relationships(table('relationships')),
            text_units=readers.read_indexer_text_units(table('text_units')),
            community_reports=readers.read_indexer_reports(table('community_reports'), communities, 2))
        self.engine = LocalSearch(
            model=self, context_builder=builder, tokenizer=tok,
            system_prompt=PROMPT.read_text('utf8'), response_type='简短回答，100 字以内，保留来源。若没有依据直接说明。',
            context_builder_params=dict(max_context_tokens=WINDOW, text_unit_prop=.52,
                                        community_prop=.05, top_k_mapped_entities=5,
                                        use_community_summary=True, top_k_relationships=3, include_entity_rank=True,
                                        include_relationship_weight=True))
        self.embed_digest = next(m['digest'] for m in client('tags')['models'] if m['name']==BGE)

    def embedding(self, input):
        query = input[0]
        if query not in self.seen:
            response = self.client('embed', dict(model=BGE, input=input, truncate=False, keep_alive=0, options={'num_gpu':0}))
            self.seen[query] = response['embeddings'][0]
        return Obj(first_embedding=self.seen[query])

    def similarity_search_by_text(self, text, text_embedder, k):
        vec = self.np.asarray(text_embedder(text), dtype='float32')
        assert vec.shape == (1024,) and self.np.isfinite(vec).all()
        ranked = self.vectors.to_table(columns=['id'], nearest=dict(
            column='vector', q=vec, k=k, metric='cosine')).to_pylist()
        self.seeds = [self.by_id[r['id']] for r in ranked if r['id'] in self.by_id]
        return [Obj(document=Obj(id=r['id'])) for r in ranked]

    async def completion_async(self, messages, **_):
        messages = [dict(role=m['role'], content=m['content']) for m in messages]
        r = self.client('chat', dict(model=live.MODEL, messages=messages, stream=False, think=False,
                                    keep_alive='10m',options=dict(live.OPTIONS, num_predict=GRAPH_LIMIT)))
        self.usage = dict(input=r['prompt_eval_count'], output=r['eval_count'], reason=r['done_reason'])
        assert self.usage['input'] + GRAPH_LIMIT < live.OPTIONS['num_ctx']
        async def output():
            yield Obj(choices=[Obj(delta=Obj(content=r['message']['content']))])
        return output()

    def retrieve(self, query):
        result = asyncio.run(self.engine.search(query))
        ctx = result.context_data
        records = {k:len(v) for k,v in ctx.items()}
        rows = ctx['sources'][['id','text']].to_dict('records')
        assert records['entities'] and rows and result.response.strip(), records
        assert len(source_hits(KB, dict(sources=rows))) == len(rows)
        return dict(query=query, response=result.response, sources=rows, records=records,
                    seeds=self.seeds, calls=self.usage, bge=self.embed_digest,
                    graph_context_sha256=live.sha(result.context_text))


def plan_path(key):
    return OUT / f'{key}-plan.json'


def query_path(query):
    return OUT / 'graph' / (live.sha(query) + '.json')


def plans(client):
    for key,(raw,*_) in live.dataset().items():
        path = plan_path(key)
        if path.exists():
            assert report.read(path)['brief']==raw
            continue
        model = live.Local(client)
        plan = A1Agent(model)._plan(raw)
        assert plan['source']=='llm' and model.calls[0]['reason']=='stop'
        save(path, dict(brief=raw, plan=plan, call=model.calls[0], digest=live.DIGEST))
        print(key,plan['sub_queries'][:2], flush=True)


def create_graph_cache(client):
    graph = LocalGraph(client)
    queries = list(dict.fromkeys(q for key in live.dataset()
                                for q in report.read(plan_path(key))['plan']['sub_queries']))
    # Prepare embeddings for the possible dimension followups in the same batch
    # to avoid keeping both Qwen and BGE resident on an 8 GB device.
    from agents.a1_requirement.agent import _dimension_request, _dimension_query
    extra = [_dimension_query(r) for q in queries if (r := _dimension_request(q))]
    unseen = [q for q in queries if not query_path(q).exists()]
    pending = [q for q in dict.fromkeys(unseen+extra) if not query_path(q).exists()]
    if pending:
        response=client('embed', dict(model=BGE, input=pending, truncate=False,keep_alive='10m'))
        graph.seen.update(zip(pending,response['embeddings'],strict=True))
        client('embed',dict(model=BGE, input=[], keep_alive=0))
    for i,q in enumerate(unseen,1):
        rec = graph.retrieve(q)
        save(query_path(q),rec)
        print(i, len(unseen), q[:30], rec['records'], rec['calls'],flush=True)
    # New queries are generated only by the real A1 feedback loop.
    def lookup(q):
        if not query_path(q).exists():
            print('retrieving followup',q,flush=True)
            rec = graph.retrieve(q)
            save(query_path(q),rec)
            print('followup', q,rec['records'],flush=True)
        return report.read(query_path(q))
    for key in live.dataset():
        retrieve(key,True,lookup)
    assert any(report.read(query_path(q))['records'].get('relationships',0) for q in queries)


def retrieve(key, sources, lookup=None):
    row = report.read(plan_path(key))
    asked=[]
    def batch(queries):
        q, = queries
        asked.append(q)
        data = lookup(q) if lookup else report.read(query_path(q))
        assert data['query']==q
        hits = source_hits(KB,dict(sources=data['sources'])) if sources else []
        if sources:
            assert hits
            from knowledge.service import GraphRAGService
            service = object.__new__(GraphRAGService)
            service.kb_dir = KB
            result=service._sdk_result(dict(response=data['response'], context={'sources':data['sources']}),'local')
            assert result.hits == hits
            return [result]
        return [RetrievalResult(data['response'], 'local')]
    planner = Obj(chat=lambda *args, **kwargs:row['call']['answer'])
    ir1 = A1Agent(planner,kb_batch=batch,max_workers=1).run(dict(raw_text=row['brief']))
    calls = [c for t in ir1['retrieval_trace'] for c in t['attempts']]
    assert all(c['level']=='local' and c['status'] in ('summary_only','document') for c in calls)
    assert len(calls)==len(asked) and ir1['sub_queries']==row['plan']['sub_queries']
    return ir1, asked


def generate(client, variant):
    fingerprint = SOURCE_FILES
    for key in (['probe'] if variant.startswith('probe') else live.dataset()):
        route = variant.removesuffix('-final')
        path = OUT / f'{key}-{variant}.json'
        if path.exists():
            continue
        print(key, variant, flush=True)
        if route in ('scoped','scoped-old','probe','probe-old'):
            record=report.read(OUT/'scoped'/f'{key}.json')
            ir1, asked = record['ir1'],record['queries']
            assert ir1['sub_queries']==report.read(plan_path(key))['plan']['sub_queries']
        else:
            ir1, asked = retrieve(key, variant!='summary')
        plan = report.read(plan_path(key))
        model = live.Local(client)
        model.calls.append(plan['call'])
        base = {"updated":"sources", "scoped":"scoped-old", "probe":"probe-old"}.get(route)
        original = report.read(OUT / f"{key}-{base}.json") if base else None
        if original:
            assert dimensions.canonical(ir1) == dimensions.canonical(original["ir1"])
            assert original["model"] == live.DIGEST and original["options"] == live.OPTIONS
        reused = []

        def paired_chat(messages, **kwargs):
            if original:
                call = original["calls"][len(model.calls)]
                if (call["messages"] == messages and not call["error"]
                        and min(live.LIMITS[call["phase"]], kwargs["max_tokens"]) == call["max_tokens"]):
                    reused.append(call["phase"])
                    model.calls.append(call)
                    return call["answer"]
            return model.chat(messages, **kwargs)

        ir2 = A2Agent(Obj(chat=paired_chat)).run(ir1)
        assert all(not c['error'] and c['input']+c['max_tokens'] < live.OPTIONS['num_ctx'] for c in model.calls)
        data = dict(case=key,version=variant,ir1=ir1,ir2=ir2,queries=asked,calls=model.calls,
                    model=live.DIGEST,options=live.OPTIONS,code=fingerprint,reused=reused)
        save(path,data)
        print('case', [p['name'] for p in ir2['parameters'] if p['source_type']=='case'],flush=True)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',nargs='?',default='verify',choices=['collect','baseline','updated','verify','scoped','probe-plan','probe-old','probe','final','render'])
    action=parser.parse_args().action
    if action == "verify":
        from .graph_report import verify
        return verify(OUT)
    dimensions.setup()
    os.environ['LITELLM_LOCAL_MODEL_COST_MAP']='True'
    if action == "render":
        # Re-run the complete current A2 on the previous exact calls. No model or DB.
        for route in ("updated", "scoped", "probe"):
            for key in (["probe"] if route == "probe" else live.dataset()):
                data = report.read(OUT / f"{key}-{route}-final.json")
                calls = iter(data["calls"][1:])

                def replay(messages, **kwargs):
                    call = next(calls)
                    assert call["messages"] == messages
                    assert min(live.LIMITS[call["phase"]], kwargs["max_tokens"]) == call["max_tokens"]
                    return call["answer"]

                ir2 = A2Agent(Obj(chat=replay)).run(data["ir1"])
                assert next(calls, None) is None
                assert len(ir2["parameters"]) == len(data["ir2"]["parameters"])
                for before, after in zip(data["ir2"]["parameters"], ir2["parameters"], strict=True):
                    assert before == dict(after, trace_id=before["trace_id"])
                    after["trace_id"] = before["trace_id"]
                path = OUT / f"{key}-{route}-delivery.json"
                row = dict(data, ir2=ir2, code=SOURCE_FILES, version=route + "-delivery")
                if path.exists():
                    assert report.read(path) == row
                else:
                    save(path, row)
        print("Replayed 11 A2 deliveries. All model prompts, budgets and parameter rows unchanged.")
        return
    sys.path.insert(0, str(ROOT / 'scripts'))
    from eval_agent import isolate_child_processes
    isolate_child_processes()
    (OUT/'graph').mkdir(exist_ok=True,parents=True)
    if action=='probe-plan':
        os.environ.update(CUDA_VISIBLE_DEVICES='-1', ROCR_VISIBLE_DEVICES='-1', GGML_VK_VISIBLE_DEVICES='-1')
    with live.serve() as client:
        if action=='probe-plan':
            brief=("请为中型浅水侧扫拖鱼出一份外形初步设计。主体为圆柱耐压段，两端安装锥段。"
                   "主体耐压段长度为 1200 mm，主体外径为 200 mm。首锥长度、尾锥长度尚未确定，"
                   "请查同类拖鱼设计案例，分别给出这两项的参考取值、原文出处和适用限制。"
                   "查不到的保持待确认，不要从总长反推。")
            if plan_path('probe').exists():
                raise FileExistsError(plan_path('probe'))
            model=live.Local(client)
            plan=A1Agent(model)._plan(brief)
            assert plan['source']=='llm' and model.calls[0]['reason']=='stop'
            save(plan_path('probe'), dict(brief=brief,plan=plan,call=model.calls[0],digest=live.DIGEST))
            print(plan['sub_queries'])
        elif action=='collect':
            plans(client)
            create_graph_cache(client)
        elif action=='baseline':
            for name in ['agent','evidence','prompts']:
                assert (ROOT/'py-engine/agents/a2_scheme'/f'{name}.py').read_bytes()==(OUT/f'original-{name}.py.txt').read_bytes()
            for variant in ('summary','sources','scoped-old'):
                generate(client,variant)
        else:
            if action=='probe-old':
                for name in ['agent','evidence','prompts']:
                    assert SOURCE_FILES['agents.a2_scheme.'+name]==live.sha((OUT/f'original-{name}.py.txt').read_bytes())
            routes = ("updated", "scoped", "probe")
            if action == "final":
                routes = tuple(v + "-final" for v in routes)
            elif action != "updated":
                routes = (action,)
            for variant in routes:
                generate(client,variant)


if __name__ == '__main__':
    run()
