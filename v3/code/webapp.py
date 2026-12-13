#!/usr/bin/env python3
"""Local web interface for the campaign planner; Python standard library only."""
from __future__ import annotations
import csv, importlib, json, math, sqlite3, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    from .workbench import add_follow_up, create_workspace, delete_workspace
    from .workbench_agent import ai_status, cancel_workspace_ai_run, get_workspace_with_live_runs, list_workspaces_with_live_runs, run_workspace_agent
except ImportError:
    from workbench import add_follow_up, create_workspace, delete_workspace
    from workbench_agent import ai_status, cancel_workspace_ai_run, get_workspace_with_live_runs, list_workspaces_with_live_runs, run_workspace_agent

ROOT=Path(__file__).resolve().parents[1]
WEB=ROOT/'code/web'
OUT=ROOT/'output.csv'
REQUESTS=ROOT/'dataset/marketing_requests.csv'
_lock=threading.RLock()
_run={'running':False,'started_at':None,'finished_at':None,'message':'','returncode':None}


def read_rows(path):
    with path.open(newline='',encoding='utf-8') as f:return list(csv.DictReader(f))

def read_plans():
    if not OUT.exists():return {}
    plans={}
    for row in read_rows(OUT):
        for key in ('allocations_json','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json'):
            try:row[key]=json.loads(row[key])
            except (TypeError,json.JSONDecodeError):row[key]=[]
        try:row['unallocated_budget_usd']=float(row['unallocated_budget_usd'])
        except (TypeError,ValueError):row['unallocated_budget_usd']=0
        plans[row['case_id']]=row
    return plans


def request_map():return {r['case_id']:r for r in read_rows(REQUESTS)}

def campaign_brands():
    if not hasattr(campaign_brands,'values'):
        con=sqlite3.connect(ROOT/'dataset/ads.sqlite')
        campaign_brands.values={cid:brand for cid,brand in con.execute("select campaign_id, min(brand) from ads where ad_source='campaign' group by campaign_id")}
        con.close()
    return campaign_brands.values

def wilson_interval(events, total, z=1.959963984540054):
    """Two-sided 95% Wilson score interval for an observed binomial rate."""
    if events is None or total is None or total <= 0 or events < 0 or events > total:return None
    p=events/total;z2=z*z;den=1+z2/total
    center=(p+z2/(2*total))/den
    half=z*math.sqrt((p*(1-p)+z2/(4*total))/total)/den
    return [round(max(0,center-half)*100,2),round(min(1,center+half)*100,2)]

def enrich_guardrails(plan):
    if not plan:return plan
    for metric in plan.get('decision_metrics_json',[]):
        sec=metric.get('secondary') or {};lowhigh=wilson_interval(sec.get('numerator'),sec.get('denominator'))
        if not lowhigh:
            sec['uncertainty']={'method':'Wilson score, two-sided 95%','status':'counts unavailable'}
            continue
        limit=sec.get('limit');operator=sec.get('operator');point_pass=sec.get('meets_limit')
        if sec.get('status')!='confirmed':status='Awaiting settled report'
        elif point_pass is False:status='Observed rate breaches limit'
        elif limit is None:status='No numeric limit to compare'
        elif operator=='<=':status='Interval within limit' if lowhigh[1]<=limit else 'Interval overlaps limit'
        elif operator=='>=':status='Interval within limit' if lowhigh[0]>=limit else 'Interval overlaps limit'
        else:status='Limit operator unavailable'
        sec['uncertainty']={'method':'Wilson score, two-sided 95%','interval_pct':lowhigh,'status':status,'conservative_bound_pct':lowhigh[1] if operator=='<=' else lowhigh[0] if operator=='>=' else None}
    return plan


def run_batch():
    with _lock:
        if _run['running']:return False
        _run.update(running=True,started_at=__import__('datetime').datetime.now().astimezone().isoformat(timespec='seconds'),finished_at=None,message='Running the 500-request agent…',returncode=None)
    def work():
        try:
            p=subprocess.run([sys.executable,str(ROOT/'code/main.py')],cwd=ROOT,text=True,capture_output=True,timeout=900)
            message=(p.stdout or p.stderr or 'Agent run finished.').strip()[-2000:]
            with _lock:_run.update(running=False,finished_at=__import__('datetime').datetime.now().astimezone().isoformat(timespec='seconds'),message=message,returncode=p.returncode)
        except Exception as exc:
            with _lock:_run.update(running=False,finished_at=__import__('datetime').datetime.now().astimezone().isoformat(timespec='seconds'),message=str(exc),returncode=1)
    threading.Thread(target=work,daemon=True).start()
    return True


def summary():
    reqs=request_map();plans=read_plans();allocated=sum(float(a.get('allocation_usd',0)) for p in plans.values() for a in p['allocations_json'])
    spent_budget=sum(float(r.get('budget_usd') or 0) for r in reqs.values())
    return {'total_cases':len(reqs),'planned_cases':len(plans),'allocated_usd':round(allocated,2),'campaign_budgets_usd':round(spent_budget,2),'last_run':_run.copy()}


def case_list(params):
    reqs=request_map();plans=read_plans();q=(params.get('q',[''])[0] or '').lower().strip();objective=params.get('objective',['all'])[0]
    page=max(1,int(params.get('page',['1'])[0]));limit=min(100,max(1,int(params.get('limit',['50'])[0])))
    values=[]
    for cid,r in reqs.items():
        if objective!='all' and r.get('objective')!=objective:continue
        text=' '.join((cid,r.get('campaign_id',''),r.get('client_name',''),r.get('objective',''),r.get('question',''))).lower()
        if q and q not in text:continue
        p=plans.get(cid,{})
        values.append({'case_id':cid,'campaign_id':r.get('campaign_id'),'client':campaign_brands().get(r.get('campaign_id'),r.get('campaign_id')),'objective':r.get('objective'),'budget_usd':float(r.get('budget_usd') or 0),'as_of':r.get('as_of'),'unallocated_budget_usd':p.get('unallocated_budget_usd'),'allocation_count':len(p.get('allocations_json',[])),'rationale':p.get('rationale','Plan not generated yet.')})
    start=(page-1)*limit
    objectives=sorted({r.get('objective','') for r in reqs.values()})
    return {'total':len(values),'page':page,'limit':limit,'objectives':objectives,'cases':values[start:start+limit]}


def case_detail(case_id):
    req=request_map().get(case_id);plan=read_plans().get(case_id)
    if not req:return None
    req['client_name']=campaign_brands().get(req.get('campaign_id'),req.get('campaign_id'))
    return {'request':req,'plan':enrich_guardrails(plan)}


def case_workroom_context(case_id):
    """Build a compact, cutoff-safe evidence file for a Workroom draft."""
    req=request_map().get(case_id)
    if not req:return None
    campaign_id=req.get('campaign_id');as_of=req.get('as_of') or '9999-12-31'
    req={**req,'client_name':campaign_brands().get(campaign_id,campaign_id)}
    plan=read_plans().get(case_id,{})

    def rows(database,sql,params=()):
        con=sqlite3.connect(ROOT/'dataset'/database);con.row_factory=sqlite3.Row
        try:return [dict(row) for row in con.execute(sql,params)]
        finally:con.close()

    scopes=rows('case_scopes.sqlite','select * from case_scopes where case_id=? order by scope_id',(case_id,))
    ads=rows('ads.sqlite',"select * from ads where campaign_id=? and ad_source='campaign' order by ad_id",(campaign_id,))
    scope_ids=list(dict.fromkeys(x['scope_id'] for x in scopes));ad_ids=list(dict.fromkeys(x['ad_id'] for x in ads))
    deliveries=[];outcomes=[];secondary=[];limits=[];comparison_arms=[];video_segments=[]
    if scope_ids and ad_ids:
        scope_marks=','.join('?' for _ in scope_ids);ad_marks=','.join('?' for _ in ad_ids)
        deliveries=rows('delivery_report.sqlite',f"select * from delivery_report where scope_id in ({scope_marks}) and ad_id in ({ad_marks}) and delivery_date<=? order by delivery_date,delivery_id",(*scope_ids,*ad_ids,as_of))
        delivery_ids=list(dict.fromkeys(x['delivery_id'] for x in deliveries))
        if delivery_ids:
            marks=','.join('?' for _ in delivery_ids)
            outcomes=rows('outcome_reports.sqlite',f"select * from outcome_reports where delivery_id in ({marks}) and reported_on<=? order by reported_on,report_id",(*delivery_ids,as_of))
            secondary=rows('secondary_reports.sqlite',f"select * from secondary_reports where delivery_id in ({marks}) and reported_on<=? order by reported_on,report_id",(*delivery_ids,as_of))
            comparison_arms=rows('ab_tests.sqlite',f"select * from ab_tests where delivery_id in ({marks}) and reported_on<=? order by comparison_id,arm_id",(*delivery_ids,as_of))
            video_segments=rows('video_segment_metrics.sqlite',f"select * from video_segment_metrics where delivery_id in ({marks}) and reported_on<=? order by delivery_id,segment_start_ms",(*delivery_ids,as_of))
        limits=rows('ad_limits.sqlite',f"select * from ad_limits where scope_id in ({scope_marks}) and ad_id in ({ad_marks}) and effective_on<=? and reported_on<=? order by reported_on,limit_id",(*scope_ids,*ad_ids,as_of,as_of))
        valid_pairs={(s,a) for s in scope_ids for a in ad_ids}
        limits=[x for x in limits if (x['scope_id'],x['ad_id']) in valid_pairs]

    outcome_by_delivery={}
    for row in outcomes:outcome_by_delivery.setdefault(row['delivery_id'],[]).append(row)
    secondary_by_delivery={}
    for row in secondary:secondary_by_delivery.setdefault(row['delivery_id'],[]).append(row)
    joined=[{'delivery':d,'outcomes':outcome_by_delivery.get(d['delivery_id'],[]),'secondary_reports':secondary_by_delivery.get(d['delivery_id'],[])} for d in deliveries]
    plan_summary={key:plan.get(key) for key in ('allocations_json','decision_metrics_json','comparisons_json','evidence_refs_json','rationale','unallocated_budget_usd') if key in plan}
    payload={
        'source_note':f'Case-scoped campaign evidence. Delivery and report rows are limited to dates on or before {as_of}. Outcome and secondary reports are joined by delivery_id.',
        'request':req,
        'campaign_ads':ads,
        'case_scope_records':scopes,
        'ad_limits_as_of_cutoff':limits,
        'joined_delivery_and_outcome_records':joined,
        'completed_comparison_assignments':comparison_arms,
        'video_segment_metrics':video_segments,
        'existing_agent_plan':plan_summary,
    }
    content=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
    # The Workroom accepts up to 1 MB per attachment. If a case has unusually
    # many raw delivery segments, preserve exact totals in an aggregate export.
    if len(content.encode('utf-8'))>900_000:
        grouped={}
        for item in joined:
            d=item['delivery'];key=(d['ad_id'],d['scope_id'])
            g=grouped.setdefault(key,{'ad_id':key[0],'scope_id':key[1],'delivery_rows':0,'delivery_ids':[],'impressions':0,'clicks':0,'interactions':0,'video_starts':0,'spend_usd':0.0,'outcomes':{},'secondary_reports':{}})
            g['delivery_rows']+=1
            if len(g['delivery_ids'])<100:g['delivery_ids'].append(d['delivery_id'])
            for metric in ('impressions','clicks','interactions','video_starts'):g[metric]+=int(d.get(metric) or 0)
            g['spend_usd']+=float(d.get('spend_usd') or 0)
            latest_outcomes={};latest_secondary={}
            for r in item['outcomes']:
                k=(r['event'],r['stage'])
                if k not in latest_outcomes or str(r.get('reported_on') or '')>str(latest_outcomes[k].get('reported_on') or ''):latest_outcomes[k]=r
            for r in item['secondary_reports']:
                k=(r['metric'],r['window_days'])
                if k not in latest_secondary or str(r.get('reported_on') or '')>str(latest_secondary[k].get('reported_on') or ''):latest_secondary[k]=r
            for r in latest_outcomes.values():
                key2=str((r['event'],r['stage']));prev=g['outcomes'].get(key2,{'event':r['event'],'stage':r['stage'],'count':0})
                prev['count']+=int(r.get('count') or 0);g['outcomes'][key2]=prev
            for r in latest_secondary.values():
                key2=str((r['metric'],r['window_days']));prev=g['secondary_reports'].get(key2,{'metric':r['metric'],'window_days':r['window_days'],'numerator':0,'denominator':0})
                prev['numerator']+=int(r.get('numerator') or 0);prev['denominator']+=int(r.get('denominator') or 0);g['secondary_reports'][key2]=prev
        payload['joined_delivery_and_outcome_records']=[{**g,'spend_usd':round(g['spend_usd'],2),'outcomes':list(g['outcomes'].values()),'secondary_reports':list(g['secondary_reports'].values())} for g in grouped.values()]
        payload['source_note']+=f' Raw export exceeded the attachment size cap; delivery and report counts are aggregated by ad_id and scope_id across {len(joined)} delivery rows. Sample delivery IDs are included per group.'
        content=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
    safe_case=''.join(c for c in case_id if c.isalnum() or c in '-_') or 'campaign'
    objective=str(req.get('objective') or 'campaign goal').replace('_',' ')
    title=f"{req['client_name']} · {campaign_id} decision review"[:120]
    limit=f"{req.get('secondary_operator') or '≤'} {req.get('secondary_limit_pct')}% {req.get('secondary_metric') or 'secondary metric'}" if req.get('secondary_limit_pct') not in ('',None) else str(req.get('secondary_metric') or 'stated secondary limit')
    prompt=(f"Analyze {campaign_id} for {req['client_name']} as of {as_of}. {req.get('question') or ''} "
            f"Use the attached case-scoped evidence export. Recommend only eligible ad + scope placements supported by confirmed qualifying outcomes; state the budget split, keep the {limit} guardrail, and leave unsupported spend unallocated. Identify missing or pending evidence explicitly.").strip()
    context=(f"Client: {req['client_name']} · Campaign: {campaign_id} · Case: {case_id}\n"
             f"Objective: {objective} · Budget: ${float(req.get('budget_usd') or 0):,.2f} · Evidence cutoff: {as_of}\n"
             f"Qualifying outcome: {req.get('success_event') or 'see request'} · Protected limit: {limit}.\n"
             f"The attached JSON contains this case's scope rules, campaign ads, published delivery rows, outcome/secondary reports joined by delivery_id, applicable ad limits, completed comparison assignments, video segment metrics, and the existing plan where available. Pre-filling this item does not send data to OpenAI; AI mode still requires the Workroom's explicit approval.")
    return {'case_id':case_id,'title':title,'prompt':prompt,'context':context,
            'dataset_file':{'name':f'{safe_case}_campaign_evidence.json','content':content}}


def live_replan(case_id):
    req=request_map().get(case_id)
    if not req:return None
    sys.path.insert(0,str(ROOT/'code'))
    agent=importlib.import_module('main')
    if not hasattr(live_replan,'tools'):live_replan.tools=agent.CampaignTools(ROOT)
    plan,trace=agent.make_plan(req,live_replan.tools)
    for key in ('allocations_json','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json'):
        plan[key]=json.loads(plan[key])
    plan['unallocated_budget_usd']=float(plan['unallocated_budget_usd'])
    return enrich_guardrails(plan),trace

class Handler(BaseHTTPRequestHandler):
    server_version='ProofPace/1.2'
    def log_message(self,fmt,*args):print(f'[web] {self.address_string()} {fmt % args}')
    def send_json(self,obj,status=200):
        data=json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(data)
    def read_json(self,max_bytes=9_000_000):
        try:length=int(self.headers.get('Content-Length','0'))
        except ValueError:raise ValueError('Invalid Content-Length')
        if length<=0 or length>max_bytes:raise ValueError('Request body must be between 1 byte and 9 MB')
        raw=self.rfile.read(length)
        try:value=json.loads(raw.decode('utf-8'))
        except (UnicodeError,json.JSONDecodeError):raise ValueError('Request body must be valid UTF-8 JSON')
        if not isinstance(value,dict):raise ValueError('Request body must be a JSON object')
        return value
    def do_GET(self):
        u=urlparse(self.path);path=u.path
        if path in ('/','/index.html','/workroom') or path.startswith('/workroom/'):
            data=(WEB/'index.html').read_bytes();self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(data);return
        if path=='/logo.svg':
            data=(WEB/'logo.svg').read_bytes();self.send_response(200);self.send_header('Content-Type','image/svg+xml; charset=utf-8');self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','public, max-age=3600');self.end_headers();self.wfile.write(data);return
        if path=='/api/overview':return self.send_json(summary())
        if path=='/api/cases':
            try:return self.send_json(case_list(parse_qs(u.query)))
            except Exception as e:return self.send_json({'error':str(e)},400)
        if path.startswith('/api/cases/') and path.endswith('/workroom-context'):
            cid=path[len('/api/cases/'):-len('/workroom-context')]
            try:
                context=case_workroom_context(cid)
                return self.send_json(context or {'error':'Unknown case id'},200 if context else 404)
            except Exception as e:return self.send_json({'error':str(e)},500)
        if path.startswith('/api/cases/'):
            cid=path.removeprefix('/api/cases/');detail=case_detail(cid)
            return self.send_json(detail or {'error':'Unknown case id'},200 if detail else 404)
        if path=='/api/run/status':return self.send_json(_run.copy())
        if path=='/api/workroom-ai/status':return self.send_json(ai_status())
        if path=='/api/workspaces':return self.send_json({'workspaces':list_workspaces_with_live_runs()})
        if path.startswith('/api/workspaces/'):
            wid=path.removeprefix('/api/workspaces/')
            try:work=get_workspace_with_live_runs(wid)
            except ValueError as e:return self.send_json({'error':str(e)},400)
            return self.send_json(work or {'error':'Unknown work item'},200 if work else 404)
        return self.send_json({'error':'Not found'},404)
    def do_POST(self):
        path=urlparse(self.path).path
        if path=='/api/workspaces':
            try:return self.send_json(create_workspace(self.read_json()),201)
            except ValueError as e:return self.send_json({'error':str(e)},400)
        if path.startswith('/api/workspaces/') and path.endswith('/ai-run'):
            wid=path[len('/api/workspaces/'):-len('/ai-run')]
            try:
                work=run_workspace_agent(wid,self.read_json(max_bytes=200_000))
                return self.send_json(work or {'error':'Unknown work item'},202 if work else 404)
            except ValueError as e:return self.send_json({'error':str(e)},400)
            except RuntimeError as e:return self.send_json({'error':str(e)},502)
        if path.startswith('/api/workspaces/') and path.endswith('/cancel') and '/ai-runs/' in path:
            wid,run_id=path[len('/api/workspaces/'):].removesuffix('/cancel').split('/ai-runs/',1)
            try:
                work=cancel_workspace_ai_run(wid,run_id)
                return self.send_json(work or {'error':'Unknown AI run'},200 if work else 404)
            except ValueError as e:return self.send_json({'error':str(e)},400)
            except RuntimeError as e:return self.send_json({'error':str(e)},502)
        if path.startswith('/api/workspaces/') and path.endswith('/follow-up'):
            wid=path[len('/api/workspaces/'):-len('/follow-up')]
            try:
                work=add_follow_up(wid,self.read_json())
                return self.send_json(work or {'error':'Unknown work item'},200 if work else 404)
            except ValueError as e:return self.send_json({'error':str(e)},400)
        if path=='/api/run':
            ok=run_batch();return self.send_json({'started':ok,'last_run':_run.copy()},202 if ok else 409)
        if path.startswith('/api/cases/') and path.endswith('/replan'):
            cid=path[len('/api/cases/'):-len('/replan')]
            try:
                result=live_replan(cid)
                return self.send_json({'plan':result[0],'trace':result[1]} if result else {'error':'Unknown case id'},200 if result else 404)
            except Exception as e:return self.send_json({'error':str(e)},500)
        return self.send_json({'error':'Not found'},404)
    def do_DELETE(self):
        path=urlparse(self.path).path
        if path.startswith('/api/workspaces/'):
            wid=path.removeprefix('/api/workspaces/')
            try:deleted=delete_workspace(wid)
            except ValueError as e:return self.send_json({'error':str(e)},400)
            return self.send_json({'deleted':deleted},200 if deleted else 404)
        return self.send_json({'error':'Not found'},404)

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--host',default='127.0.0.1');p.add_argument('--port',type=int,default=8000);args=p.parse_args()
    print(f'Proof & Pace available at http://{args.host}:{args.port} (Ctrl+C to stop)')
    ThreadingHTTPServer((args.host,args.port),Handler).serve_forever()
