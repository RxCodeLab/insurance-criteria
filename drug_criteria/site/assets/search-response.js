function createSearchResponse({compareValues}){
  const responseIdentityFields=['query','date','filters','mode','build','session','generation'];
  function ledgerOf(record,member){
    if(!member){
      const end=record.valid_to||null;
      return {valid_from:record.effective_date||null,valid_to:end,status:record.status==='deleted'?'deleted':'in_force',
        ...(record.partial?{partial:true}:{}),...(record.end_unknown?{end_unknown:true}:end?{ended_by:'successor'}:{}),
        ...(record.unverified_from?{unverified_from:record.unverified_from}:{})};
    }
    const ended=member.intervals?.some(span=>span.length>2);
    const segments=member.intervals?.filter(span=>span.length===2);
    return {valid_from:member.valid_from,valid_to:member.valid_to,unverified_from:member.unverified_from,
      snapshot:member.kind==='snapshot',status:member.kind==='deletion'?'deleted':'in_force',
      ...(member.earlier_unknown?{start_unknown:true,known_from:member.valid_from??member.known_from}:member.known_from?{known_from:member.known_from}:{}),
      ...(ended?{ended_by:'successor',valid_to:segments?.at(-1)?.[1]??null}:
        segments?.length?{segments}:member.valid_to?{ended_by:'successor'}:{}),
      conflicts:member.conflicts,partial:member.partial||member.kind==='observation'};
  }
  function responseIdentityValue(value){
    if(Array.isArray(value))return value.map(responseIdentityValue);
    if(value&&typeof value==='object')return Object.fromEntries(Object.keys(value).sort().map(
      key=>[key,responseIdentityValue(value[key])]));
    return value;
  }
  function responseRequestGate(){
    const fields=responseIdentityFields;
    let latest=null,generation=0;
    const key=request=>JSON.stringify(fields.map(field=>responseIdentityValue(request[field])));
    return {
      submit(request){
        const next={...request,generation:++generation};
        latest=key(next);
        return next;
      },
      invalidate(){latest=null},
      accepts(request,current){
        return latest!==null&&request&&key(request)===latest&&
          key({...current,generation:request.generation})===latest;
      }
    };
  }
  const coverageMembers=new WeakMap();
  function datedStateReader(records,origins,coverage,spec,dates,day){
    if(!coverageMembers.has(coverage))coverageMembers.set(coverage,new Map([...(coverage.benefit_members??[]),...(coverage.date_members??[])].map(member=>
      [dates.memberKey(member.item_id,member.revision_id,member.attachment_ordinal),member])));
    const members=coverageMembers.get(coverage),feeds=coverage.response_feeds??{},rows=new Map(),states=new Map();
    const context=responseContext({feeds},spec,dates,day),uncovered=spec.date_adapter.uncovered_member_state;
    function inventoryRow(index){
      if(rows.has(index))return rows.get(index);
      const record=records[index],origin=origins[index];
      let row=null;
      if(origin&&spec.filters.criterion_feeds.includes(origin.source)&&
          !(origin.source.startsWith('mohw_')&&!/^(?:mohw-)?[0-9]+$/.test(record.sequence.split(':')[0]))){
        const member=dates.forRecord(record,members)??dates.noticeMember(record);
        // The drug history leaves out reprints and printings that another one replaced the same day.
        const ledger=ledgerOf(!member&&origin.source==='mohw_drug'?{...record,partial:true}:record,member);
        row={series:origin.source,item_id:record.key,revision_id:String(index),ledger,
          role:ledger.partial?'observation':'operative',title:record.title,index};
      }
      rows.set(index,row);
      return row;
    }
    function state(index){
      if(states.has(index))return states.get(index);
      const row=inventoryRow(index);
      let value;
      if(row){
        const member=context.member(row),rowState=member?dates.state(member,day):null;
        const own=row.series==='hira_onc'&&!(Object.hasOwn(feeds,row.series)&&covers(feeds[row.series],day))?
          dates.noticeMember(records[index]):null;
        if(row.role==='observation'&&!rowState&&row.ledger.valid_to&&row.ledger.valid_to<=day&&
            Object.hasOwn(feeds,row.series)&&covers(feeds[row.series],day))value={state:'종료',label:'종료',stands:false};
        else{
          const read=own||member;
          value=read?{state:dates.state(read,day),label:dates.label(read,day),stands:read.proof.length>0&&dates.stands(read,day)}:
            {state:uncovered,label:uncovered,stands:false};
        }
      }
      states.set(index,value);
      return value;
    }
    function empty(allowed=null){
      let names=spec.filters.criterion_feeds;
      if(allowed){
        const series=new Set();
        records.forEach((record,index)=>{
          const row=inventoryRow(index);
          if(row&&allowed(record,index))series.add(row.series);
        });
        names=names.filter(name=>series.has(name));
      }
      if(!names.length)return {state:'no_match',uncovered_feeds:[]};
      return responseEmptyState(responseInventory({date:day,filters:{series:names}},{inventory:[],feeds},spec,dates));
    }
    return {state,empty};
  }
  function publishedDatedStates(records,origins,coverage,spec,dates,day,allowed=null){
    const reader=datedStateReader(records,origins,coverage,spec,dates,day),states=new Map();
    records.forEach((record,index)=>{
      const value=reader.state(index);
      if(value)states.set(index,value);
    });
    return {states,empty:reader.empty(allowed)};
  }
  function responseEmptyLine(empty,spec,feeds){
    const labels=spec.labels.feeds,names=feeds=>feeds.map(name=>labels[name]??'기타 자료').join(', ');
    const iso=value=>`${value.slice(0,4)}-${value.slice(4,6)}-${value.slice(6)}`;
    const reason=empty.reason??{};
    if(empty.state==='partial'){
      const count=reason.count===null?'(건수 미상)':`${reason.count.toLocaleString('en-US')}건`;
      return `일치하는 급여기준 없음 · 시점을 확정하지 못한 개정 ${count}은 확인하지 못함 (${names(reason.feeds)})`;
    }
    if(empty.state!=='uncovered')return '일치하는 급여기준 없음';
    const entries=new Map((reason.feeds??[]).map(entry=>[entry.feed,entry]));
    const parts=empty.uncovered_feeds.map(name=>{
      const entry=entries.get(name),window=entry?.window;
      const observed=!entry||feeds[name].historical==='verified'?null:feeds[name].observed_days;
      const detail=!entry?'확인 기록 없음':entry.hole?`${iso(entry.hole.from)}~${iso(entry.hole.until)} 확인 중단`:
        window.from===window.until?`${iso(window.from)} 자료만 확인`:
        observed&&observed.length<=3?`${observed.map(iso).join('·')} 자료만 확인`:
        observed?`${iso(window.from)}~${iso(window.until)} 중 ${observed.length}일 자료만 확인`:
        `${iso(window.from)}~${iso(window.until)}만 확인`;
      return `${names([name])}(${detail})`;
    });
    return `확인한 자료에서 일치하는 급여기준 없음 · 이날 확인하지 못한 자료: ${parts.join(', ')}`;
  }
  function responseEmptyState(evidence){
    const uncovered_feeds=[...new Set([...evidence.missing,...evidence.outside.map(row=>row.feed)])].sort(compareValues);
    if(evidence.missing.length)return {state:'uncovered',uncovered_feeds,
      reason:{code:'feed_missing',checked_through:evidence.retainedThrough??null}};
    if(evidence.outside.length)return {state:'uncovered',uncovered_feeds,reason:{code:'outside_window',feeds:evidence.outside}};
    if(evidence.unplaced)return {state:'partial',uncovered_feeds,reason:evidence.unplaced};
    return {state:'no_match',uncovered_feeds};
  }
  const covers=(feed,value)=>feed.first_covered<=value&&value<=feed.verified_through&&
    !feed.holes.some(hole=>hole.from<=value&&value<=hole.until)&&
    (feed.historical==='verified'||feed.observed_days?.includes(value));
  function responseContext(trusted,spec,dates,day){
    const feeds=new Map(),retained=new Map();
    const names=row=>row.feeds?.length?row.feeds:[row.feed??row.series];
    const shift=(value,step)=>{
      const date=new Date(dates.iso(value)+'T00:00:00Z');
      date.setUTCDate(date.getUTCDate()+step);
      return date.toISOString().slice(0,10).replaceAll('-','');
    };
    for(const [name,feed] of Object.entries(trusted.feeds??{})){
      const validSpan=(start,end)=>dates.valid(start)&&dates.valid(end)&&start<=end;
      if(feed.feed!==name||!validSpan(feed.first_covered,feed.verified_through)||
        !['verified','unknown'].includes(feed.historical)||!Array.isArray(feed.holes)||
        !feed.holes.every(hole=>validSpan(hole.from,hole.until)&&feed.first_covered<=hole.from&&hole.until<=feed.verified_through)||
        (feed.historical!=='verified'&&!feed.observed_days?.length)||
        (feed.last_success!==undefined&&!(dates.valid(feed.last_success)&&feed.verified_through<=feed.last_success))||
        (feed.unplaced!==undefined&&feed.unplaced!==null&&!(Number.isInteger(feed.unplaced)&&feed.unplaced>=0))||
        !(feed.observed_days??[]).every(value=>dates.valid(value)&&feed.first_covered<=value&&value<=feed.verified_through))continue;
      (feed.ledger_missing?retained:feeds).set(name,feed);
    }
    function horizon(feed){
      if(covers(feed,day))return feed.historical==='verified'?feed.verified_through:day;
      if(feed.historical!=='verified'){
        return (feed.observed_days??[]).filter(value=>value<day&&covers(feed,value)).sort().at(-1);
      }
      if(day<=feed.first_covered)return undefined;
      let candidate=[shift(day,-1),feed.verified_through].sort()[0];
      let hole;
      while((hole=feed.holes.find(item=>item.from<=candidate&&candidate<=item.until))){
        if(hole.from<=feed.first_covered)return undefined;
        candidate=shift(hole.from,-1);
      }
      return candidate>=feed.first_covered?candidate:undefined;
    }
    function retainedHorizon(feed){
      const inside=value=>feed.holes.some(hole=>hole.from<=value&&value<=hole.until);
      if(feed.historical!=='verified')return (feed.observed_days??[]).filter(value=>
        feed.first_covered<=value&&value<=feed.verified_through&&!inside(value)).sort().at(-1);
      let candidate=feed.verified_through,hole;
      while((hole=feed.holes.find(item=>item.from<=candidate&&candidate<=item.until)))candidate=shift(hole.from,-1);
      return candidate>=feed.first_covered?candidate:undefined;
    }
    function member(row){
      const ledger=row.ledger,bounds=names(row).map(name=>feeds.get(name));
      const unknown=bounds.includes(undefined),windows=bounds.filter(Boolean);
      const snapshots=windows.filter(window=>window.historical!=='verified');
      const feed=unknown?null:windows.length===1?windows[0]:{
        first_covered:windows.map(window=>window.first_covered).sort().at(-1),
        verified_through:windows.map(window=>window.verified_through).sort()[0],
        holes:windows.flatMap(window=>window.holes),historical:snapshots.length?'unknown':'verified',
        observed_days:(snapshots[0]?.observed_days??[]).filter(value=>snapshots.every(window=>window.observed_days?.includes(value))),
      };
      const start=ledger.start_unknown?ledger.known_from:ledger.valid_from;
      if(ledger.observation_kind||ledger.partial||ledger.replaced||(!start&&!ledger.segments?.length))return null;
      const checked=feed?horizon(feed):null;
      const proof=checked?[{checked_through:checked}]:[];
      const base={kind:'operative',valid_from:start,valid_to:null,unverified_from:ledger.unverified_from,proof};
      if(ledger.snapshot)return {...base,kind:'snapshot',unverified_from:null,proof:start&&checked<start?[]:proof};
      if(ledger.grace_until){
        const afterGrace=shift(ledger.grace_until,1),stop=ledger.successor_from&&ledger.successor_from<afterGrace?ledger.successor_from:afterGrace;
        base.intervals=[[start,stop],[stop,null,'ended']];
      }else if(ledger.status==='deleted')base.kind='deletion';
      else{
        base.valid_from=ledger.applies_from&&ledger.applies_basis==='care_date'?ledger.applies_from:start;
        base.valid_to=ledger.valid_to??null;
        if(ledger.start_unknown)Object.assign(base,{earlier_unknown:true,known_from:ledger.known_from});
        else if(ledger.known_from)base.known_from=ledger.known_from;
        const end=base.valid_to;
        if(ledger.segments?.length){
          base.valid_from=ledger.segments.map(span=>span[0]).sort()[0];
          Object.assign(base,{valid_to:null,intervals:ledger.segments});
        }else if(end&&['deletion','successor'].includes(ledger.ended_by)){
          Object.assign(base,{valid_to:null,intervals:[[base.valid_from,end],[end,null,'ended']]});
        }else if(ledger.end_unknown||end&&row.series==='hira_guideline'){
          Object.assign(base,{valid_to:null,intervals:[[base.valid_from,end]]});
        }
        if(ledger.conflicts?.length)base.conflicts=ledger.conflicts;
      }
      if(unknown)return {...base,kind:'snapshot'};
      if(covers(feed,day)||dates.state(base,day)===spec.date_adapter.uncovered_member_state)return base;
      if(!proof.length)return {...base,kind:'snapshot'};
      const end=base.valid_to;
      return {...base,intervals:end?[[base.valid_from,end],[end,null,'ended']]:[[base.valid_from,null]]};
    }
    return {feeds,retained,names,member,retainedHorizon};
  }
  function responseInventory(request,trusted,spec,dates){
    const day=request.date;
    const {feeds,retained,names,member,retainedHorizon}=responseContext(trusted,spec,dates,day);
    const inventory=(trusted.inventory??[]).map(row=>{
      const value=member(row);
      return {...row,state:value?dates.state(value,day):null,label:value?dates.label(value,day):null,member:value};
    });
    const requested=new Set(trusted.requested_feeds??[]);
    const series=request.filters.series?.length?request.filters.series:spec.filters.criterion_feeds;
    for(const name of series){
      requested.add(name);
      for(const feed of trusted.series_feeds?.[name]??[])requested.add(feed);
      for(const row of inventory)if(row.series===name)for(const feed of names(row))requested.add(feed);
    }
    const missing=[],outside=[],horizons=[];
    for(const name of [...requested].sort(compareValues)){
      const feed=feeds.get(name);
      if(!feed){
        missing.push(name);
        if(retained.has(name))horizons.push(retainedHorizon(retained.get(name))??null);
      }else if(!covers(feed,day)){
        const range={feed:name,window:{from:feed.first_covered,until:feed.verified_through}};
        const hole=feed.holes.find(part=>part.from<=day&&day<=part.until);
        if(hole)range.hole={from:hole.from,until:hole.until};
        outside.push(range);
      }
    }
    const counts=[...requested].filter(name=>feeds.has(name)).sort(compareValues)
      .map(name=>[name,feeds.get(name).unplaced===undefined?0:feeds.get(name).unplaced]).filter(([,count])=>count!==0);
    const unplaced=counts.length?{code:'unplaced_revisions',count:counts.some(([,count])=>count===null)?null:
      counts.reduce((total,[,count])=>total+count,0),feeds:counts.map(([name])=>name)}:null;
    return {inventory,missing,outside,unplaced,retainedThrough:horizons.includes(null)?null:horizons.sort()[0]??null};
  }
  return {responseIdentityFields,ledgerOf,datedStateReader,publishedDatedStates,responseEmptyLine,responseEmptyState,responseIdentityValue,responseInventory,
    responseRequestGate};
}
if(typeof module!=='undefined'&&module.exports)module.exports=createSearchResponse;
