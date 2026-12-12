const targetPin=document.querySelector('meta[name="search-targets"]');
const targetData={index:null,shards:new Map()};
const TARGET_LINK='이 대상의 급여·가격·관련 근거 보기 →';
async function verifiedJson(path,digest){
  const response=await fetch(`${path}?v=${digest}`);
  if(!response.ok)throw new Error(`HTTP ${response.status}`);
  const bytes=await response.arrayBuffer();
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
  if(hex!==digest)throw new Error('약제 대상 자료의 버전이 다릅니다.');
  return JSON.parse(new TextDecoder().decode(bytes));
}
function targetSection(matches){
  const section=el('section',undefined,'block');section.id='sec-targets';
  section.append(el('h2','약제 대상'));
  const list=el('ul',undefined,'target-matches');
  for(const match of matches){
    const item=el('li');
    item.append(el('strong',match.label),' ',el('span',`${match.level} · ${match.reason}`,'meta'),' ');
    const anchor=el('a',TARGET_LINK);anchor.href=match.path;anchor.dataset.coverageLink='';
    item.append(anchor);
    list.append(item);
  }
  section.append(list);
  return section;
}
async function productTargets(index,current,shard){
  const [[,rows]]=hiraProductGroups(current.hiraRows);
  const found=new Map();
  for(const row of rows.slice(0,24)){
    const code=row[0].toLowerCase(),key=targetShard(code);
    const values=key&&await shard(key);
    for(const [,,id] of values?.[code]||[]){
      if(!found.has(id)&&index.targets[id]){
        const [path,label,level]=index.targets[id];
        found.set(id,{id,path,label,level,reason:`품목 일치: ${row[1].split('_(')[0]}`});
      }
    }
    if(found.size)break;
  }
  return [...found.values()];
}
async function showTargets(current){
  if(!targetPin)return;
  try{
    if(!targetData.index)targetData.index=await loadPinned(targetPin,value=>{
      if(value?.version!==1||!value.targets||!value.names||!value.shards)throw new Error('약제 대상 색인 형식이 올바르지 않습니다.');
      return value;
    });
    const index=targetData.index,code=codeKey(current.query),prefix=code&&targetShard(code),shards={};
    const shard=async key=>{
      if(!index.shards[key])return null;
      if(!targetData.shards.has(key))targetData.shards.set(key,await verifiedJson(`targets/codes/${key}.json`,index.shards[key]));
      return targetData.shards.get(key);
    };
    if(prefix&&index.shards[prefix])shards[prefix]=await shard(prefix);
    if(current!==view)return;
    let matches=targetMatches(index,shards,current.query);
    if(!matches.length&&!code&&current.hiraRows?.length)matches=await productTargets(index,current,shard);
    if(current!==view)return;
    document.getElementById('sec-targets')?.remove();
    if(!matches.length)return;
    root.prepend(targetSection(matches));
    orderSections();
    coverageDates?.refreshLinks();
  }catch(error){
    console.error(error);
  }
}

const stage4bPin=document.querySelector('meta[name="search-stage4b"]');
const stage4bSite=stage4bPin?Stage4b.pinned('',stage4bPin):null;
const stage4bAreas=[['치료재료','sec-stage4b-material','치료재료 대상'],['행위','sec-stage4b-procedure','행위 대상'],
  ['산정특례','sec-stage4b-special','산정특례']];
const stage4bSources={'28658':'보건복지부 치료재료 고시','43592':'보건복지부 선별급여 목록',
  '36723':'보건복지부 행위수가 고시','3074384':'심평원 품명 관측','15021028':'심평원 수가 코드 관측',
  '15077713':'심평원 행위 통계','36368':'보건복지부 산정특례','criterion':'보건복지부 급여기준'};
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
    const label=row.path?pinnedTargetLink(row.label,row.path):el('strong',row.label);
    const evidence=row.proof||row.last||row.spans?.[0];
    const official=row.source||row.official_url||(Array.isArray(evidence?.[2])?evidence[2][6]:undefined);
    const metadata=[row.namespace!=='3074384'&&stage4bSources[row.namespace],Stage4b.operations[row.operation],row.state,
      row.effective&&dateLabel(row.effective)+' 시행',row.notice&&'제'+row.notice+'호',
      row.announcements?.map(([day])=>'변경 예고 '+dateLabel(day)).join(' · '),
      row.last&&dateLabel(row.last[0])+'까지 '+row.last[1]+' 확인',
      row.observed&&dateLabel(row.observed)+' 관측',row.review_year&&row.review_year+' 심사년도',
      row.released&&dateLabel(row.released)+' 공개',row.rights].filter(Boolean).join(' · ');
    item.append(label,' ',el('span',metadata,'meta'));
    if(row.selective){
      item.append(' · ',el('strong',Stage4b.selectiveRateText(row.selective)));
      const groups=el('ul');
      for(const [scope,,,fields] of row.selective.groups){
        const group=el('li','적용 범위 '+Stage4b.selectiveScope(scope));
        const labels={code_name:'구분',printed_code:'코드 근거',copay_rate:'본인부담률 근거'};
        for(const [field,label] of Object.entries(labels)){
          if(!fields[field])continue;
          const [value,[notice,,,,line,column,url]]=fields[field];
          const detail=field==='code_name'?' '+value:'';
          group.append(' · ',pinnedTargetLink(`${label}${detail} · 제${notice}호 · 행 ${line} · 열 ${column}`,url));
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
        const scope=field==='code_name'?` · 제${notice}호 · 행 ${line} · 열 ${column}`:'';
        item.append(' · ',pinnedTargetLink(label+' '+value+unit+scope,url));
      }
    }
    if(official&&(row.path!==official||row.namespace==='15021028')){
      item.append(' · ',pinnedTargetLink(row.namespace==='3074384'?'심평원 출처':'출처',official));
      if(row.namespace==='criterion'&&row.current_notice&&CoverageDate.valid(row.checked_through)){
        item.dataset.currentScope='';
        const note=el('span',' · 기준 그대로','notice-current');
        Object.assign(note.dataset,{noticeCurrent:'',eligible:'true',checked:row.checked_through});
        item.append(note);
      }
    }
    if(row.field_locators?.length){
      const evidence=el('details');evidence.append(el('summary','마지막 확인의 항목별 근거'));
      const sources=el('ul');
      for(const [notice,attachment,,table,line,column,url] of row.field_locators){
        const source=el('li');
        source.append(pinnedTargetLink(`제${notice}호 · 첨부 ${attachment} · 표 ${table} · 행 ${line}`+
          (column?` · 열 ${column}`:''),url));
        sources.append(source);
      }
      evidence.append(sources);item.append(evidence);
    }
    if(row.successor)item.append(' · ',pinnedTargetLink('후속 기준',row.successor));
    if(row.predecessor)item.append(' · ',pinnedTargetLink('이전 기준',row.predecessor));
    list.append(item);
  }
  section.append(list);
  return section;
}
async function showStage4b(current){
  if(!stage4bSite||!current)return;
  const day=coverageDates?.current(),inForce=coverageDates?.inForceOnly();
  const identity=JSON.stringify([current.query,day,activeFilters,inForce,stage4bPin.dataset.sha256,current.criteria.map(group=>group[0].key)]);
  if(current.stage4b===identity)return;
  current.stage4b=identity;
  current.stage4bCounts=[];
  const clear=()=>{
    for(const [,id] of stage4bAreas)document.getElementById(id)?.remove();
    document.getElementById('sec-stage4b-alternates')?.remove();
  };
  clear();
  current.stage4bState=CoverageDate.valid(day)?'pending':'idle';
  renderStatus();
  if(current.stage4bState==='idle')return;
  const active=()=>current===view&&current.stage4b===identity&&current.query===queryTerms().join(' ');
  function place(rows,complete){
    if(!active())return;
    clear();
    const canBrowse=!inForce&&!activeFilters.type&&!activeFilters.cancer&&!activeFilters.line;
    const ranked=new Set(current.criteria.map(group=>group[0].key));
    const byArea=rows.filter(row=>(!activeFilters.area||row.area===activeFilters.area)&&
      !activeFilters.cancer&&!activeFilters.line&&(!inForce||row.state==='시행 중')&&
      (!activeFilters.type||row.namespace==='criterion'&&[ALL_CRITERIA,'급여기준 · 보건복지부 보험급여 고시'].includes(activeFilters.type)));
    current.stage4bCounts=[];
    for(const [area,id,title] of stage4bAreas){
      const matches=byArea.filter(row=>row.area===area&&row.namespace!=='fee_lookup'&&
        !(row.namespace==='criterion'&&(ranked.has(row.item_id)||row.path.includes('#revision-bfdc1ac50b785697')&&row.state!=='시행 중')));
      const section=stage4bSection(id,title,matches);
      if(section){
        root.append(section);
        const materialItems=matches.filter(row=>row.namespace==='3074384'||row.namespace==='28658'&&row.scope==='item');
        const repeated=new Set(materialItems.map(row=>row.path)).size<materialItems.length;
        current.stage4bCounts.push([id,repeated?title+' 근거':title,matches.length]);
      }
    }
    if(complete&&canBrowse){
      const alternate=el('p',undefined,'meta block');alternate.id='sec-stage4b-alternates';
      if((!activeFilters.area||activeFilters.area==='치료재료')&&
          !byArea.some(row=>row.namespace==='3074384'||row.namespace==='28658'&&row.scope==='item')){
        alternate.append(pinnedTargetLink('치료재료 품명에서 검색',Stage4b.dated('targets/material.html?q='+encodeURIComponent(current.query),day)));
      }
      for(const row of byArea.filter(row=>row.namespace==='fee_lookup')){
        if(alternate.childNodes.length)alternate.append(' · ');
        alternate.append(pinnedTargetLink(row.label+' 심평원 수가 코드 조회 안내 · 직접 확인',row.path));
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
    const rows=await Stage4b.resolve(stage4bSite,manifest,current.query,day,{active,partial:rows=>place(rows,false)});
    place(rows,true);
  }catch(error){
    if(!active())return;
    console.error(error);
    current.stage4bState='failed';
    renderStatus();
  }
}
