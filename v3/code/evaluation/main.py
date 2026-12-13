#!/usr/bin/env python3
"""Constraint, provenance, temporal, sample and test-feasibility evaluator."""
from __future__ import annotations
import csv,json,sqlite3,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'output.csv'; TRACE=ROOT/'code/evaluation/scored_agent_traces.jsonl'
EXPECTED=['case_id','allocations_json','unallocated_budget_usd','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json','rationale']
JCOLS=EXPECTED[1:2]+EXPECTED[3:7]
def read_csv(p):
    with open(p,newline='',encoding='utf-8') as f:return list(csv.DictReader(f))
def table(db,sql,args=()):
    c=sqlite3.connect(ROOT/'dataset'/f'{db}.sqlite');c.row_factory=sqlite3.Row
    return [dict(x) for x in c.execute(sql,args)]
def decode_lists(row):
    out={}
    for k in JCOLS:
        try:
            v=json.loads(row[k]);
            if not isinstance(v,list) or any(not isinstance(x,dict) for x in v):raise ValueError('not array of objects')
            out[k]=v
        except Exception as e:raise ValueError(f'{k}: {e}')
    return out
def norm_alloc(v):return sorted((x['ad_variant_id'],x['scope']['scope_id'],round(float(x['allocation_usd']),2)) for x in v)

def secondary_proof_passes(sec):
    """Accept either a settled passing rate or an explicitly required, verified adverse-bound pass."""
    if not isinstance(sec,dict) or sec.get('meets_limit') is not True:return False
    if sec.get('status')=='confirmed':return True
    if sec.get('status')!='pending' or sec.get('worst_case_proven') is not True or sec.get('worst_case_meets_limit') is not True:return False
    try:
        total=int(sec['adjudicated_count'])+int(sec['unresolved_count'])
        unresolved=int(sec['unresolved_count'])
        events=int(sec['adjudicated_events'])
        op=sec['operator'];limit=float(sec['limit'])
        adverse=events+unresolved if op=='<=' else events
        recomputed=100.0*adverse/total
        if total<=0 or abs(recomputed-float(sec['worst_case_pct']))>.011:return False
        return (op=='<=' and recomputed<=limit+.001) or (op=='>=' and recomputed>=limit-.001)
    except (KeyError,TypeError,ValueError,ZeroDivisionError):
        return False

def sample_plans():
    sys.path.insert(0,str(ROOT/'code'))
    import main as agent
    tools=agent.CampaignTools(ROOT); reqs=agent.load_requests(ROOT/'dataset/sample_marketing_requests.csv')
    plans={}
    for r in reqs:
        p,_=agent.make_plan(r,tools);plans[r['case_id']]=p
    return reqs,plans

def main():
    requests=read_csv(ROOT/'dataset/marketing_requests.csv'); req_by={x['case_id']:x for x in requests}
    rows=read_csv(OUT);plan_by={x['case_id']:x for x in rows}
    traces=[json.loads(x) for x in TRACE.read_text(encoding='utf-8').splitlines() if x.strip()] if TRACE.exists() else []
    trace_by={x['case_id']:x for x in traces}
    scopes={x['scope_id']:x for x in table('case_scopes','select * from case_scopes')}
    ads={x['ad_id']:x for x in table('ads','select * from ads')}
    deliveries={x['delivery_id']:x for x in table('delivery_report','select * from delivery_report')}
    outcomes={x['report_id']:x for x in table('outcome_reports','select * from outcome_reports')}
    secondaries={x['report_id']:x for x in table('secondary_reports','select * from secondary_reports')}
    limits={x['limit_id']:x for x in table('ad_limits','select * from ad_limits')}
    ab_rows=table('ab_tests','select * from ab_tests');tests={}
    for x in ab_rows:tests.setdefault(x['comparison_id'],[]).append(x)
    segments={x['segment_report_id']:x for x in table('video_segment_metrics','select * from video_segment_metrics')}
    brief_paths={p.relative_to(ROOT/'dataset').as_posix() for p in (ROOT/'dataset/campaign_briefs').glob('*.md')}
    sample_reqs,sample=sample_plans()
    errors_by={cid:[] for cid in req_by};steps_by={cid:[] for cid in req_by}
    if list(plan_by)!=list(req_by):
        for cid in req_by:
            if cid not in plan_by:errors_by[cid].append('missing scored output row')
        for cid in set(plan_by)-set(req_by):errors_by.setdefault(cid,[]).append('unexpected case_id')
    if len(rows)!=len(req_by):
        for cid in req_by:errors_by[cid].append(f'row count mismatch: expected {len(req_by)}, got {len(rows)}')
    if len(traces)!=len(req_by):
        for cid in req_by:errors_by[cid].append(f'trace coverage mismatch: expected {len(req_by)}, got {len(traces)}')
    for cid,r in req_by.items():
        p=plan_by.get(cid)
        if not p:continue
        e=errors_by[cid]; steps=steps_by[cid]
        if list(p.keys())!=EXPECTED:e.append('output header/order differs from published contract')
        try:cells=decode_lists(p)
        except ValueError as x:e.append(str(x));continue
        al=cells['allocations_json'];metrics=cells['decision_metrics_json'];creative=cells['creative_recommendations_json'];comparisons=cells['comparisons_json'];refs=cells['evidence_refs_json']
        budget=float(r['budget_usd']);total=0; byscope={}; byad={}
        try:un=float(p['unallocated_budget_usd'])
        except Exception:un=-1;e.append('unallocated budget is not numeric')
        metric_map={(m.get('ad_variant_id'),m.get('scope',{}).get('scope_id')):m for m in metrics}
        active={}
        for x in limits.values():
            if x['scope_id'] not in {s['scope_id'] for s in scopes.values() if s['case_id']==cid}:continue
            if x['reported_on']<=r['as_of'] and x['effective_on']<=r['as_of'] and not any(k in x['reason'].lower() for k in ('next-cycle','not approved for the current booking','revoked','expired','too late to use')):
                key=(x['ad_id'],x['scope_id'])
                if key not in active or x['reported_on']>active[key]['reported_on']:active[key]=x
        for a in al:
            try:
                aid=a['ad_variant_id'];sid=a['scope']['scope_id'];amt=float(a['allocation_usd']);total+=amt
                s=scopes.get(sid);ad=ads.get(aid);m=metric_map.get((aid,sid))
                if not s or s['case_id']!=cid or s['eligible']!=1:e.append(f'allocation {aid}/{sid} uses an ineligible or wrong-case scope')
                if not ad or ad['campaign_id']!=r['campaign_id'] or ad['ad_source']!='campaign':e.append(f'allocation {aid} is not a client ad from the requested campaign')
                if amt<=0:e.append(f'allocation {aid}/{sid} is nonpositive')
                if s and s['max_spend_usd'] is not None:
                    byscope[sid]=byscope.get(sid,0)+amt
                    if byscope[sid]>float(s['max_spend_usd'])+.011:e.append(f'cumulative scope cap exceeded for {sid}')
                byad[(aid,sid)]=byad.get((aid,sid),0)+amt
                lim=active.get((aid,sid))
                if lim and lim['max_spend_usd'] is not None and byad[(aid,sid)]>float(lim['max_spend_usd'])+.011:e.append(f'ad cap exceeded for {aid}/{sid}')
                if lim and lim['remaining_capacity'] is not None:
                    cpa=(m or {}).get('primary',{}).get('value')
                    if (m or {}).get('primary',{}).get('name')=='cost_per_outcome' and cpa is not None and byad[(aid,sid)]>float(lim['remaining_capacity'])*float(cpa)+.011:e.append(f'outcome capacity exceeded for {aid}/{sid}')
                if not m:e.append(f'missing decision metrics for allocated {aid}/{sid}')
                elif (m.get('eligible') is not True or m.get('creative_compliant') is not True or m.get('primary',{}).get('status') not in ('confirmed','projected') or (m.get('primary',{}).get('status')=='projected' and not m.get('projected_qualifying_outcomes')) or not secondary_proof_passes(m.get('secondary'))):e.append(f'funded {aid}/{sid} lacks eligible creative, settled/projected primary, or compliant secondary proof')
                steps.append(f'validated funded {aid}/{sid}: campaign, case scope, cumulative caps, settled or explicit full-block primary, secondary limit')
            except Exception as x:e.append(f'malformed allocation: {x}')
        if abs(total+un-budget)>.011:e.append('rollout allocations plus unallocated budget do not equal request budget')
        if total>budget+.011:e.append('rollout exceeds request budget')
        # Validate dated provenance by source type; a future settling record is allowed as pending evidence if already reported.
        for ref in refs:
            sid=ref.get('source_id')
            if sid in deliveries:
                if deliveries[sid]['delivery_date']>r['as_of']:e.append(f'post-cutoff delivery cited: {sid}')
            elif sid in outcomes:
                if outcomes[sid]['reported_on']>r['as_of']:e.append(f'post-cutoff outcome report cited: {sid}')
            elif sid in secondaries:
                if secondaries[sid]['reported_on']>r['as_of']:e.append(f'post-cutoff secondary report cited: {sid}')
            elif sid in limits:
                if limits[sid]['reported_on']>r['as_of'] or limits[sid]['effective_on']>r['as_of']:e.append(f'post-cutoff ad limit cited: {sid}')
            elif sid in tests:
                if max(x['reported_on'] for x in tests[sid])>r['as_of']:e.append(f'post-cutoff A/B test cited: {sid}')
            elif sid in segments:
                if segments[sid]['reported_on']>r['as_of']:e.append(f'post-cutoff video segment cited: {sid}')
            elif sid in scopes or sid in ads or sid==cid or sid in brief_paths or (isinstance(sid,str) and sid.startswith('media/')):pass
            else:e.append(f'unknown evidence source_id: {sid}')
        steps.append('validated source IDs and as_of publication/delivery dates')
        # Test costs use post-rollout budget only, never reduce unallocated rollout funds.
        for c in comparisons:
            if c.get('status')=='proposed' and c.get('estimated_cost_usd') is not None:
                arm=float(c.get('arm_minimum_usd') or 0);fee=float(c.get('setup_fee_usd') or 0);cost=2*arm+fee
                avail=budget-total
                if abs(float(c['estimated_cost_usd'])-cost)>.011:e.append(f"{cid} proposed test total cost is not 2 arms plus fee")
                if abs(float(c['available_for_test_usd'])-avail)>.011:e.append(f"{cid} proposed test available balance does not equal budget after rollout")
                if bool(c.get('fits_budget'))!=(cost<=avail+.001):e.append(f'{cid} proposed test budget-fit flag is wrong')
                if abs(float(c.get('aggregate_shortfall_usd',0))-max(0,cost-avail))>.011:e.append(f'{cid} test shortfall is incorrect')
                if abs(float(p['unallocated_budget_usd'])-(budget-total))>.011:e.append(f'{cid} test cost was included in rollout unallocated arithmetic')
                target=c.get('target_result_date');result=c.get('estimated_earliest_result_date')
                if target and result and c.get('fits_deadline') is not None and bool(c['fits_deadline'])!=(result<=target):e.append(f'{cid} proposed test deadline flag disagrees with result and target dates')
                if c.get('timing_note') and 'duration is unspecified' in c['timing_note'].lower() and c.get('fits_deadline') is True:e.append(f'{cid} test claims a feasible deadline despite unspecified delivery duration')
        steps.append('validated future test cost, fees, fit and separation from rollout balance')
        # Creative and comparison references must be present in the evidence list.
        ref_ids={x.get('source_id') for x in refs}
        for cr in creative:
            if cr.get('source_id') and cr['source_id'] not in ref_ids:e.append('creative recommendation source is not cited')
            if cr.get('ad_variant_id') is not None and cr['ad_variant_id'] not in ads:e.append('creative recommendation references unknown ad')
        for c in comparisons:
            if c.get('status')=='analyzed' and c.get('comparison_id'):
                testrows=tests.get(c['comparison_id'],[])
                if not testrows:e.append(f"unknown completed comparison {c['comparison_id']}")
                elif any(x['reported_on']>r['as_of'] for x in testrows):e.append(f"completed comparison {c['comparison_id']} leaks post-cutoff design")
                arm_ids={x['arm_id'] for x in testrows}
                if not set(c.get('arms',[])).issubset(arm_ids):e.append(f"completed comparison {c['comparison_id']} arm IDs unsupported")
                expected_by_arm={}
                for tr in testrows:expected_by_arm.setdefault(tr['arm_id'],set()).add(tr['delivery_id'])
                for ar in c.get('arm_results',[]):
                    if set(ar.get('delivery_ids',[]))!=expected_by_arm.get(ar.get('arm_id'),set()):e.append(f"completed comparison {c['comparison_id']} {ar.get('arm_id')} deliveries do not match the recorded arm")
                    for did in ar.get('delivery_ids',[]):
                        if did not in deliveries or deliveries[did]['delivery_date']>r['as_of']:e.append(f"completed comparison {c['comparison_id']} includes invalid/post-cutoff delivery {did}")
                if c['comparison_id'] not in ref_ids:e.append(f"completed comparison {c['comparison_id']} is not cited in evidence refs")
                elif any(did not in ref_ids for ar in c.get('arm_results',[]) for did in ar.get('delivery_ids',[])):e.append(f"completed comparison {c['comparison_id']} arm delivery missing from evidence refs")
        steps.append('checked creative citations and completed comparison arms')
        # Tool trace coverage and verifier invocation.
        tr=trace_by.get(cid)
        if not tr:e.append('missing agent tool trace')
        else:
            names={x.get('name') for x in tr.get('tools',[])}
            required={'get_campaign_brief','get_case_context','query_performance_funnel','inspect_ab_tests','inspect_creative_and_segments','validate_plan_constraints'}
            if not required.issubset(names):e.append('trace lacks one or more required retrieval/verification tools')
            if tr.get('agent_issues'):e.append('agent guardrail reported: '+'; '.join(tr['agent_issues']))
            if tr.get('sources_used')!=[x.get('source_id') for x in refs]:e.append('trace provenance list does not match output evidence refs')
        steps.append('checked per-case retrieval trace and deterministic guardrail result')
    # Compare all 37 prototypes against the supplied worked allocation plans and targeted behaviors.
    sample_results={};sample_errors=[]
    for sr in sample_reqs:
        cid=sr['case_id'];actual=sample.get(cid);expected=next((x for x in read_csv(ROOT/'dataset/sample_output.csv') if x['case_id']==cid),None)
        if not actual or not expected:sample_errors.append(f'{cid}: missing prototype row');continue
        try:
            av=json.loads(actual['allocations_json']);ev=json.loads(expected['allocations_json'])
            if norm_alloc(av)!=norm_alloc(ev):sample_errors.append(f'{cid}: allocation placements/amounts differ from worked plan')
            if abs(float(actual['unallocated_budget_usd'])-float(expected['unallocated_budget_usd']))>.011:sample_errors.append(f'{cid}: unallocated amount differs from worked plan')
            acr=json.loads(actual['creative_recommendations_json']);ecr=json.loads(expected['creative_recommendations_json'])
            if bool(acr)!=bool(ecr) or len(acr)!=len(ecr):sample_errors.append(f'{cid}: creative recommendation count differs ({len(acr)} vs {len(ecr)})')
            acmp=json.loads(actual['comparisons_json']);ecmp=json.loads(expected['comparisons_json'])
            if [x.get('status') for x in acmp]!=[x.get('status') for x in ecmp]:sample_errors.append(f'{cid}: comparison statuses differ')
        except Exception as x:sample_errors.append(f'{cid}: invalid prototype output {x}')
        if cid in ('case_636','case_637'):
            cs=json.loads(actual['comparisons_json']);proposal=next((x for x in cs if x.get('status')=='proposed'),{})
            if proposal.get('estimated_cost_usd')!=50 or proposal.get('fits_budget')!=(cid=='case_636'):sample_errors.append(f'{cid}: costed experiment feasibility differs from worked plan')
        if cid=='case_01':
            cs=json.loads(actual['comparisons_json']);
            if not any(x.get('comparison_id')=='ab-test_01' and len(x.get('arm_results',[]))==2 for x in cs):sample_errors.append('case_01: completed comparison lacks both arm results')
            if not any(x.get('status')=='proposed' for x in cs):sample_errors.append('case_01: follow-up creative test missing')
        if cid=='case_34':
            rec=json.loads(actual['creative_recommendations_json'])
            if not rec or '00:04–00:07.8' not in str(rec):sample_errors.append('case_34: measured video segment/time window missing')
        if cid=='case_32':
            cs=json.loads(actual['comparisons_json']);
            if not any(len(x.get('varied',[]))>1 and x.get('status')=='analyzed' for x in cs):sample_errors.append('case_32: multi-element comparison not identified as confounded')
        sample_results[cid]='PASS' if not any(x.startswith(cid+':') for x in sample_errors) else 'FAIL'
    for x in sample_errors:
        cid=x.split(':',1)[0]
        if cid in errors_by:errors_by[cid].append('prototype calibration: '+x)
    # Targeted scored regressions: creative/footage clearance, partial-cohort bounds, day-zero test scheduling, and brief synthesis.
    reg_checks={
        'case_642': lambda p: any(a['ad_variant_id']=='ad_191' for a in json.loads(p['allocations_json'])),
        'case_643': lambda p: all(a['ad_variant_id']!='ad_191' for a in json.loads(p['allocations_json'])),
        'case_93': lambda p: any(a['ad_variant_id']=='ad_214' for a in json.loads(p['allocations_json'])),
        'case_216': lambda p: any(a['ad_variant_id']=='ad_195' for a in json.loads(p['allocations_json'])),
        'case_456': lambda p: any(a['ad_variant_id']=='ad_194' for a in json.loads(p['allocations_json'])),
        'case_50': lambda p: any(c.get('status')=='proposed' and c.get('fits_budget') is True and c.get('fits_deadline') is True for c in json.loads(p['comparisons_json'])),
        'case_88': lambda p: any(c.get('status')=='proposed' and c.get('fits_budget') is False and c.get('fits_deadline') is True for c in json.loads(p['comparisons_json'])),
        'case_138': lambda p: any(c.get('status')=='proposed' and c.get('fits_budget') is True and c.get('fits_deadline') is True for c in json.loads(p['comparisons_json'])),
        'case_426': lambda p: any(c.get('status')=='proposed' and c.get('fits_deadline') is False for c in json.loads(p['comparisons_json'])),
        'case_433': lambda p: any(c.get('status')=='proposed' and c.get('fits_budget') is True and c.get('fits_deadline') is True for c in json.loads(p['comparisons_json'])),
        'case_459': lambda p: any(c.get('status')=='proposed' and c.get('fits_deadline') is False for c in json.loads(p['comparisons_json'])),
        'case_275': lambda p: any(cr.get('ad_variant_id') is None and cr.get('element')=='new still-image creative brief' for cr in json.loads(p['creative_recommendations_json'])),
    }
    for rcid, fn in reg_checks.items():
        if rcid in plan_by and not fn(plan_by[rcid]):
            errors_by[rcid].append('targeted multimodal/feasibility regression check failed')
    verdicts=[];passed=0
    for cid in req_by:
        errs=errors_by[cid];verdict='PASS' if not errs else 'FAIL'
        if verdict=='PASS':passed+=1
        detail='All automated checks passed.' if not errs else '; '.join(dict.fromkeys(errs))+'.'
        steptext='; '.join(steps_by[cid]) or 'checked request/output case coverage'
        verdicts.append(f"- **{cid}: {verdict}.** {detail} Steps: {steptext}.")
    sample_pass=sum(x=='PASS' for x in sample_results.values())
    content=('# Evaluation results\n\n'
      'The evaluator checks the full scored run for exact case coverage and CSV/JSON shape; case eligibility and campaign ownership; cumulative scope/ad spend caps and secondary limits; budget arithmetic; source IDs and strict as_of publication/delivery cutoffs; proposed-test cost, fees, remaining balance and deadline fields; creative/source consistency; completed comparison arms; and the per-case agent tool trace. It also reruns the agent on the supplied sample set and compares rollout allocations to the worked plans, plus targeted comparison/segment/test-feasibility checks. This deterministic evaluator does not certify visual interpretation for unannotated media or prove causality beyond the recorded experiment design.\n\n'
      f'**Scored summary:** {passed}/{len(req_by)} passed.\n'
      f'**Prototype allocation summary:** {sum(1 for x in sample_results.values() if x=="PASS")}/{len(sample_results)} passed worked-allocation and targeted behavior checks.\n\n'
      +'\n'.join(verdicts)+'\n\n## Prototype evaluation notes\n\n'
      +'\n'.join(f'- **{cid}: {status}.** Allocation plan and targeted behavior checked against sample_output.csv.' for cid,status in sample_results.items())+'\n')
    (ROOT/'code/evaluation/evaluation.md').write_text(content,encoding='utf-8')
    print(f'{passed}/{len(req_by)} scored cases passed; {sample_pass}/{len(sample_results)} prototype checks passed; wrote evaluation/evaluation.md')
    return 0 if passed==len(req_by) and sample_pass==len(sample_results) else 1
if __name__=='__main__':sys.exit(main())
