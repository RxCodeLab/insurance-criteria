const targetPin=document.querySelector('meta[name="search-targets"]');
const targetData={index:null,shards:new Map()};
async function verifiedJson(path,digest){
  const response=await fetch(`${path}?v=${digest}`);
  if(!response.ok)throw new Error(`HTTP ${response.status}`);
  const bytes=await response.arrayBuffer();
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
  if(hex!==digest)throw new Error('약제 대상 자료의 버전이 다릅니다.');
  return JSON.parse(new TextDecoder().decode(bytes));
}
function rowLinks(...links){
  const line=el('p',undefined,'row-links');line.append(...links);
  return line;
}
function targetSection(matches){
  const section=el('section',undefined,'block');section.id='sec-targets';
  const heading=el('h2','약제 정보');heading.tabIndex=-1;section.append(heading);
  const list=el('ul',undefined,'target-matches');
  for(const match of matches){
    const item=el('li');
    item.append(el('strong',match.label),facts([match.level,match.reason]));
    const anchor=el('a',match.label+' 약제 정보 보기');anchor.href=match.path;anchor.dataset.coverageLink='';anchor.dataset.drugTarget=match.id;
    item.append(rowLinks(anchor));
    list.append(item);
  }
  section.append(list);
  return section;
}
async function productTargets(index,current,shard){
  const [[,rows]]=hiraProductGroups(current.hiraRows);
  const found=new Map(),[requested,dose]=productQuery(current.query);
  for(const row of rows.slice(0,24)){
    const code=row[0].toLowerCase(),key=targetShard(code);
    const values=key&&await shard(key);
    for(const [,,id] of values?.[code]||[]){
      if(!found.has(id)&&index.targets[id]){
        const [path,label,level]=index.targets[id];
        const matched=SearchCore.productNameMatches(row[1],requested)&&(!dose||SearchCore.productDoseMatches(row[1],dose));
        found.set(id,{id,path,label,level,reason:matched?`품목 일치: ${row[1].split('_(')[0]}`:''});
      }
    }
    if(found.size)break;
  }
  return [...found.values()];
}
async function showTargets(current){
  if(!targetPin)return;
  if(!showDrugTargets()){
    current.targetQuery=null;
    current.targetState='ready';
    document.getElementById('sec-targets')?.remove();
    return;
  }
  const context=current.hiraRows||current.query;
  if(current.targetQuery===context)return;
  current.targetQuery=context;
  current.targetState='loading';
  try{
    if(!targetData.index)targetData.index=loadPinned(targetPin,value=>{
      if(value?.version!==1||!value.targets||!value.names||!value.shards)throw new Error('약제 대상 색인 형식이 올바르지 않습니다.');
      return value;
    }).catch(error=>{targetData.index=null;throw error});
    const index=await targetData.index,code=codeKey(current.query),prefix=code&&targetShard(code),shards={};
    const shard=async key=>{
      if(!index.shards[key])return null;
      if(!targetData.shards.has(key))targetData.shards.set(key,verifiedJson(`targets/codes/${key}.json`,index.shards[key])
        .catch(error=>{targetData.shards.delete(key);throw error}));
      return targetData.shards.get(key);
    };
    if(prefix&&index.shards[prefix])shards[prefix]=await shard(prefix);
    if(current!==view)return;
    let matches=targetMatches(index,shards,current.query);
    if(!matches.length&&!code&&current.hiraRows?.length)matches=await productTargets(index,current,shard);
    if(current!==view||current.targetQuery!==context||!showDrugTargets()||phasedSearch&&searchLanes(current).oncology)return;
    current.targetState='ready';
    document.getElementById('sec-targets')?.remove();
    if(!matches.length){renderStatus();return;}
    root.prepend(targetSection(matches));
    orderSections();
    coverageDates?.refreshLinks();
    renderStatus();
  }catch(error){
    if(current.targetQuery===context){current.targetQuery=null;current.targetState='failed';}
    console.error(error);
  }
}

const stage4bPin=document.querySelector('meta[name="search-stage4b"]');
const stage4bSite=stage4bPin?Stage4b.pinned('',stage4bPin):null;
const stage4bAreas=[['치료재료','sec-stage4b-material','치료재료 대상'],['행위','sec-stage4b-procedure','행위 자료'],
  ['산정특례','sec-stage4b-special','산정특례']];
const stage4bSources={'28658':'보건복지부 치료재료 고시','43592':'보건복지부 선별급여 목록',
  '36723':'보건복지부 행위수가 고시','3074384':'심평원 공개 품명','15021028':'심평원 수가 코드',
  '15077713':'심평원 행위 통계','36368':'보건복지부 산정특례','criterion':'보건복지부 급여기준'};
// Stored states name how a record was collected. Readers see where it comes from.
const stateNames={'품명 관측':'심평원 공개 품명','수가 코드 관측':'심평원 수가 코드'};
function pinnedTargetLink(label,path){
  const anchor=el('a',label);
  anchor.href=path;
  if(!path.startsWith('https://'))anchor.dataset.pinnedCareDate='';
  return anchor;
}
function stage4bSection(id,title,matches){
  if(!matches.length)return null;
  const section=el('section',undefined,'block');section.id=id;
  section.append(el('h2',title));
  const list=el('ul',undefined,'target-matches');
  for(const row of matches){
    const item=el('li');
    item.dataset.namespace=row.namespace;
    item.dataset.state=row.state;
    if(row.assignment_key)item.dataset.assignment=JSON.stringify(row.assignment_key);
    if(row.member_id)item.dataset.member=row.member_id;
    const selectiveName=row.selective?.groups[0]?.[3]?.code_name?.[0];
    const contextLabel=row.selective?`${row.label}${selectiveName?' '+selectiveName:''} 선별급여 (43592)`:
      row.namespace==='28658'?`${row.label} 치료재료 목록 (28658)`:row.label;
    item.dataset.routeLabel=row.label;
    const label=row.path?pinnedTargetLink(contextLabel,row.path):el('strong',contextLabel);
    const evidence=row.proof||row.last||row.spans?.[0];
    if(evidence)item.dataset.proof=JSON.stringify(evidence);
    if(row.item_id)item.dataset.targetId=row.item_id;
    const official=row.source||row.official_url||(Array.isArray(evidence?.[2])?evidence[2][6]:undefined);
    const dated=['시행 중','종료','해당일 확인 불가'].includes(row.state);
    const state=dated&&el('span',row.state,'coverage-state'),provider=row.namespace!=='3074384'&&stage4bSources[row.namespace];
    if(dated)state.dataset.active=String(row.state==='시행 중');
    const basis=stateNames[row.state]||row.state;
    const line=facts([state,provider,Stage4b.operations[row.operation],!dated&&!provider?.endsWith?.(basis)&&basis,
      row.effective&&dateLabel(row.effective)+' 시행',row.notice&&'제'+row.notice+'호']);
    const checked=[
      ...(row.announcements||[]).map(([day])=>'변경 예고 '+dateLabel(day)),
      row.last&&dateLabel(row.last[0])+'까지 '+row.last[1]+' 확인',
      row.observed&&dateLabel(row.observed)+' 확인',row.review_year&&row.review_year+' 심사년도',
      row.released&&dateLabel(row.released)+' 공개'].filter(Boolean);
    item.append(label,line);
    if(checked.length)item.append(facts(checked));
    if(row.rights)item.append(el('p',row.rights,'meta'));
    const links=rowLinks();
    if(row.selective){
      item.append(el('p',Stage4b.selectiveRateText(row.selective),'row-rate'));
      const groups=el('ul');
      for(const [scope,,,fields] of row.selective.groups){
        const group=el('li','적용 범위 '+Stage4b.selectiveScope(scope)+(fields.copay_rate?', 본인부담률 '+String(fields.copay_rate[0]).replace(/%$/,'')+'%':''));
        const labels={code_name:'구분',printed_code:'코드 근거',copay_rate:'본인부담률 근거'};
        for(const [field,label] of Object.entries(labels)){
          if(!fields[field])continue;
          const [value,[notice,,,,line,column,url]]=fields[field];
          const detail=field==='code_name'?' '+value:'';
          const citation=el('span',undefined,'scope-citation');
          const link=pinnedTargetLink(`${label}${detail} `,url);
          link.append(el('span',`제${notice}호`,'nowrap'),` 행 ${line} 열 ${column}`);
          citation.append(link);
          group.append(citation);
        }
        groups.append(group);
      }
      item.append(groups);
    }else{
      const labels={code_name:'구분',copay_rate:'본인부담률',registration_period:'등록기간',target:'대상',listed_codes:'상병코드'};
      for(const [field,label] of Object.entries(labels)){
        if(!row.fields?.[field])continue;
        const [value,locator]=row.fields[field];
        const [notice,,,,line,column,url]=locator;
        const unit=field==='copay_rate'&&!String(value).endsWith('%')?'%':'';
        const scope=field==='code_name'?` 제${notice}호 행 ${line} 열 ${column}`:'';
        links.append(pinnedTargetLink(label+' '+value+unit+scope,url));
      }
    }
    if(official&&(row.path!==official||row.namespace==='15021028')){
      links.append(pinnedTargetLink(row.namespace==='3074384'?'심평원 출처':'출처',official));
      if(row.namespace==='criterion'&&row.current_notice&&CoverageDate.valid(row.checked_through)){
        item.dataset.currentScope='';
        const note=el('span',' 기준 그대로','notice-current');
        Object.assign(note.dataset,{noticeCurrent:'',eligible:'true',checked:row.checked_through});
        line.append(note);
      }
    }
    if(row.last&&!row.proof&&row.namespace!=='criterion'){
      const params=new URLSearchParams(location.search);
      params.set('q',view.query);params.set('date',row.last[0]);
      links.append(pinnedTargetLink(dateLabel(row.last[0])+' 확인 내용 보기','?'+params));
    }
    if(row.successor)links.append(pinnedTargetLink('후속 기준',row.successor));
    if(row.predecessor)links.append(pinnedTargetLink('이전 기준',row.predecessor));
    if(links.childNodes.length)item.append(links);
    if(row.field_locators?.length){
      const evidence=el('details');evidence.append(el('summary','마지막 확인의 항목별 근거'));
      const sources=el('ul');
      for(const [notice,attachment,,table,line,column,url] of row.field_locators){
        const source=el('li');
        source.append(pinnedTargetLink(`제${notice}호 첨부 ${attachment} 표 ${table} 행 ${line}`+
          (column?` 열 ${column}`:''),url));
        sources.append(source);
      }
      evidence.append(sources);item.append(evidence);
    }
    list.append(item);
  }
  section.append(list);
  return section;
}
async function showStage4b(current){
  if(!stage4bSite||!current)return;
  const day=coverageDates?.current(),inForce=coverageDates?.inForceOnly();
  const chosen=new URLSearchParams(location.search).get('mode')||sessionStorage.getItem('stage4b-material-mode')||'';
  const lanes=phasedSearch?searchLanes(current):{stage:true};
  const reportsScope=/치료재료|환산지수|38049/.test(current.query);
  const procedure=SearchCore.procedureName(current.query,data.lookup.value);
  const routeQuery=procedure?SearchCore.parseQuery(procedure[1]).query:current.query;
  const identity=JSON.stringify([current.query,routeQuery,day,activeFilters,inForce,chosen,
    reportsScope?data.coverage.build:null,stage4bPin.dataset.sha256,lanes.stage]);
  if(current.stage4b===identity)return;
  current.stage4b=identity;
  current.stage4bCounts=[];
  current.refreshStage4b=null;
  const canBrowse=!inForce&&!activeFilters.type&&!activeFilters.cancer&&!activeFilters.line;
  function placeScope(scope){
    const old=document.getElementById('sec-stage4b-scope');
    const conversion=scope?.source_id==='38049'&&lanes.stage;
    const year=conversion?(current.query.match(/(?<![0-9])20[0-9]{2}(?![0-9])/)?.[0]||day.slice(0,4)):'';
    const identity=scope&&JSON.stringify([scope.dependency,scope.state,scope.source_id,scope.url,year]);
    if(identity&&old?.dataset.identity===identity)return;
    old?.remove();
    if(!scope)return;
    const status=el(conversion?'section':'p',conversion?undefined:'수록 범위: '+scope.state+' ',conversion?'block':'meta block');
    if(conversion){
      status.append(el('h2',`${year}년 환산지수는 이 사이트에 미수록`));
    }
    status.id='sec-stage4b-scope';
    Object.assign(status.dataset,{dependency:scope.dependency,state:scope.state,sourceId:scope.source_id,identity});
    status.append(pinnedTargetLink(conversion?(year==='2026'?'건강보험요양급여비용의 내역(38049) 원문':'건강보험요양급여비용의 내역 개정 이력'):'공식 원문',scope.url));
    root.append(status);
  }
  const clear=()=>{
    for(const [,id] of stage4bAreas)document.getElementById(id)?.remove();
    document.getElementById('sec-stage4b-alternates')?.remove();
    document.getElementById('sec-stage4b-exact')?.remove();
  };
  clear();
  const scopeFor=rows=>Stage4b.scopeStatus(current.query,day,data.coverage.sources||[],rows);
  placeScope(lanes.stage&&canBrowse&&CoverageDate.valid(day)?scopeFor([]):null);
  current.stage4bState=!lanes.stage?'ready':CoverageDate.valid(day)?'pending':'idle';
  renderStatus();
  if(current.stage4bState!=='pending')return;
  const active=()=>current===view&&current.stage4b===identity&&current.query===queryTerms().join(' ');
  function place(rows,complete){
    if(!active())return;
    clear();
    const byArea=rows.filter(row=>(!activeFilters.area||row.area===activeFilters.area)&&
      !activeFilters.cancer&&!activeFilters.line&&(!inForce||row.state==='시행 중')&&
      (!activeFilters.type||row.namespace==='criterion'&&[ALL_CRITERIA,'급여기준 · 보건복지부 보험급여 고시'].includes(activeFilters.type)));
    const exact=byArea.filter(row=>row.exact_code||row.assignment_key&&row.namespace!=='criterion');
    const firstAssignment=byArea.find(row=>row.assignment_key||row.exact_code);
    current.exactLeads=Boolean(firstAssignment&&firstAssignment.namespace!=='criterion');
    const exactSection=stage4bSection('sec-stage4b-exact','정확한 코드',exact);
    if(exactSection){
      root.append(exactSection);
    }
    const sections=stage4bAreas.map(([area,id,title])=>{
      const matches=byArea.filter(row=>row.area===area&&row.namespace!=='fee_lookup'&&!exact.includes(row));
      const section=stage4bSection(id,title,matches);
      return {id,title,matches,section,items:section?[...section.children[1].children]:[]};
    });
    // The criteria list can change after these rows: a criterion listed there leaves its section, the other rows stay as they are.
    const omitListed=()=>{
      const listed=new Set(current.criteria.flatMap(group=>group.map(record=>record.sequence.split(':').at(-1))));
      const counts=exactSection?[['sec-stage4b-exact','정확한 코드',exact.length]]:[];
      for(const {id,title,matches,section,items} of sections){
        const kept=matches.filter((row,i)=>{
          const keep=!(row.namespace==='criterion'&&listed.has(row.member_id)&&!row.last);
          if(!keep)items[i].remove();
          else if(!items[i].parentElement)section.children[1].insertBefore(items[i],items.slice(i+1).find(item=>item.parentElement)||null);
          return keep;
        });
        if(!kept.length){section?.remove();continue;}
        if(!section.parentElement)root.append(section);
        const materialItems=kept.filter(row=>row.namespace==='3074384'||row.namespace==='28658'&&row.scope==='item');
        const repeated=new Set(materialItems.map(row=>row.path)).size<materialItems.length;
        counts.push([id,repeated?title+' 근거':title,kept.length]);
      }
      current.stage4bCounts=counts;
    };
    omitListed();
    current.refreshStage4b=()=>{if(active()){omitListed();orderSections();}};
    if(complete&&canBrowse){
      placeScope(scopeFor(rows));
      const alternate=el('p',undefined,'meta block facts');alternate.id='sec-stage4b-alternates';
      if(scopeFor(rows)?.source_id!=='38049'&&(!activeFilters.area||activeFilters.area==='치료재료')&&
          !byArea.some(row=>row.namespace==='3074384'||row.namespace==='28658'&&row.scope==='item')){
        const params=new URLSearchParams({q:current.query});
        if(['dated','all'].includes(chosen))params.set('mode',chosen);
        alternate.append(pinnedTargetLink('치료재료 품명에서 검색',Stage4b.dated('targets/material.html?'+params,day)));
      }
      for(const row of byArea.filter(row=>row.namespace==='fee_lookup')){
        if(alternate.childNodes.length)alternate.append(' ');
        alternate.append(pinnedTargetLink(row.label+' 심평원 수가 코드 조회 안내 (직접 확인)',row.path));
      }
      if(alternate.childNodes.length)root.append(alternate);
    }
    orderSections();
    current.stage4bState=complete?'ready':'pending';
    renderStatus();
  }
  try{
    const manifest=await stage4bSite.manifest();
    if(!active())return;
    const parsed=SearchCore.parseQuery(routeQuery,day,CoverageDate.valid);
    const rows=await Stage4b.resolve(stage4bSite,manifest,routeQuery,day,
      {active,codes:parsed.codes,routes:parsed.routes,partial:rows=>place(rows,false)});
    if(!active())return;
    current.assignmentDay=day;
    current.assignments=new Map(rows.filter(row=>row.namespace==='criterion'&&row.assignment_key)
      .map(row=>[row.item_id,row.member_id]));
    current.navigational=new Map(rows.filter(row=>row.namespace==='criterion').map(row=>[row.item_id,row.member_id]));
    current.routeEvidence=new Map(rows.filter(row=>row.namespace==='criterion').map(row=>[row.member_id,row]));
    if(current.navigational.size)updateCriteria();
    place(rows,true);
  }catch(error){
    if(!active())return;
    console.error(error);
    current.stage4bState='failed';
    renderStatus();
  }
}
