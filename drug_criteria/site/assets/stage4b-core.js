const Stage4b=(()=>{
  const dates=typeof CoverageDate!=='undefined'?CoverageDate:
    typeof module!=='undefined'&&module.exports?require('./coverage-date.js'):null;
  const unknown='해당일 확인 불가';
  const states={active:'시행 중',suspended:'급여중지',ended:'종료',fields:'별지 근거',
    witness:'고시 근거',selective:'선별급여 목록 근거',special:'산정특례 목록 근거'};
  const materialFields=['name','specification','billing_unit','manufacturer','material','supplier','amount','rate',
    'class_code','class_name','coverage_category'];
  // Stored states name how a record was collected. Readers see where it comes from.
  const stateNames={'품명 관측':'심평원 공개 품명','수가 코드 관측':'심평원 수가 코드'};
  const stateName=state=>stateNames[state]||state;
  const operations={diagnosis:'진료',korean_medicine:'한방',pharmacy:'약국'};
  const fee=/^(?=[a-z0-9]*\d)[a-z0-9]{5}(?:[a-z0-9]{3,4})?$/;
  const classification=/^[가-힣][0-9]{1,4}(?:-[0-9]+)?(?:[가-힣0-9-]|\([가-힣0-9]+\))*$/;
  const key=value=>value.normalize('NFKC').replace(/[‐‑‒–—−]/g,'-').trim().toLowerCase();
  const nameKey=value=>key(value).replace(/\s+/gu,' ');
  const knownCode=value=>fee.test(value)||classification.test(value)||/^(?:[0-9]{6}|v193)$/.test(value);
  const before=value=>{
    const day=new Date(`${dates.iso(value)}T00:00:00Z`);
    day.setUTCDate(day.getUTCDate()-1);
    return day.toISOString().slice(0,10).replaceAll('-','');
  };
  function dated(path,day){
    const [page,fragment]=path.split('#');
    return `${page}${page.includes('?')?'&':'?'}date=${encodeURIComponent(day)}${fragment?'#'+fragment:''}`;
  }
  function input(phrase,selected){
    const query=phrase.trim();
    const match=/^(.+?)\s+([0-9]{8})$/u.exec(query);
    if(match&&dates.valid(match[2])&&knownCode(key(match[1])))return {query:match[1],day:match[2],inline:true};
    return {query,day:selected,inline:false};
  }
  function proof(spans,day){
    let last=null;
    for(const [start,end,state,locator] of spans){
      if(start<=day&&day<end)return {state:states[state],proof:[start,end,locator]};
      if(end<=day){
        const candidate=[before(end),states[state],locator];
        if(!last||candidate[0]>last[0])last=candidate;
      }
    }
    return {state:unknown,last};
  }
  function operativeCutoff(member,day,historical=false){
    const checked=member.proof.map(item=>item.checked_through).sort().at(-1);
    if(!checked)return null;
    const runs=member.intervals||[],conflicts=member.conflicts||[];
    const boundaries=[member.unverified_from,...(runs.length?[]:[member.valid_to])].filter(Boolean);
    const ends=runs.filter(span=>span.length===2&&span[1]&&(historical||span[0]<=day&&day<span[1])).map(span=>span[1]);
    const starts=conflicts.map(span=>span[0]).filter(start=>historical||start>day);
    if(!historical)return [checked,...[...boundaries,...ends,...starts].map(before)].sort()[0];
    const limit=[checked,before(day),...boundaries.map(before)].sort()[0];
    const candidates=[limit,...[...ends,...starts].map(before)].map(value=>value<limit?value:limit).sort().reverse();
    return candidates.find(value=>dates.state(member,value)==='시행 중')||null;
  }
  function criterion(revisions,day){
    const ordered=[...revisions].sort((a,b)=>(a.valid_from||'')<(b.valid_from||'')?1:
      (a.valid_from||'')>(b.valid_from||'')?-1:0);
    for(const member of ordered)if(dates.state(member,day)==='시행 중')return [member,'시행 중',null];
    let fallback;
    for(const member of ordered){
      if(!member.valid_from&&member.kind==='observation'&&member.valid_to&&day<member.valid_to)
        return [member,unknown,null];
      if(!member.valid_from||member.valid_from>day)continue;
      const state=dates.state(member,day);
      if(fallback)break;
      fallback=member;
      const last=operativeCutoff(member,day,true);
      if(state!==unknown||last)return [member,state,last?[last,'시행 중',member.proof]:null];
    }
    return fallback?[fallback,unknown,null]:[];
  }
  function resolveRows(rows,day){
    const results=[];
    for(const row of rows){
      const result={...row};
      if(row.spans)Object.assign(result,proof(row.spans,day));
      if(row.scoped_fields){
        delete result.scoped_fields;
        if(result.proof)result.fields=row.scoped_fields;
        else if(result.last)result.field_locators=Object.values(row.scoped_fields).map(field=>field[1]);
      }
      if(row.namespace==='criterion'){
        const [member,state,last]=criterion(row.revisions,day);
        if(!member)continue;
        Object.assign(result,{label:member.title_display,locator:member.proof,state,last,
          official_url:member.official_url,domain:member.domain,effective:member.valid_from,notice:member.notice_number,
          checked_through:state==='시행 중'?operativeCutoff(member,day):last?.[0],
          current_notice:!member.valid_to&&!member.unverified_from&&
            (state==='시행 중'||dates.proven(member,day)?.state==='시행 중'),
          path:`${member.page_path}#revision-${member.revision_id}`,member_id:member.revision_id,issued_code:member.issued_code});
        if(member.successor)result.successor=dated(member.successor.page_path,day);
        if(member.predecessor)result.predecessor=dated(member.predecessor.page_path,day);
      }
      if(row.namespace==='28658')result.announcements=(row.events||[]).filter(event=>event[1]===null);
      if(/^(targets|criteria)\//.test(result.path||''))result.path=dated(result.path,day);
      results.push(result);
    }
    const selected=new Map();
    for(const row of results.filter(row=>row.namespace==='36368')){
      const key=JSON.stringify([row.label,row.scope]),latest=selected.get(key);
      if(!latest||row.proof&&!latest.proof||!latest.proof&&(row.last?.[0]||'')>(latest.last?.[0]||''))
        selected.set(key,row);
    }
    return results.filter(row=>row.namespace!=='36368'||selected.get(JSON.stringify([row.label,row.scope]))===row);
  }
  async function hash(bytes){
    const sum=await crypto.subtle.digest('SHA-256',bytes);
    return Array.from(new Uint8Array(sum),byte=>byte.toString(16).padStart(2,'0')).join('');
  }
  const hashText=value=>hash(new TextEncoder().encode(value));
  async function browseBucket(value){
    const checksum=await hashText(value);
    return (parseInt(checksum.slice(0,2),16)%64).toString(16).padStart(2,'0');
  }
  async function exactBucket(value){
    const checksum=await hashText(value);
    return checksum.slice(0,2)+Math.floor(parseInt(checksum[2],16)/8);
  }
  function pinned(root,pin){
    const cache=new Map();
    async function verified(path,digest){
      if(!/^[0-9a-f]{64}$/.test(digest))throw new Error('대상 자료 해시 형식이 올바르지 않습니다.');
      if(!cache.has(path+'@'+digest)){
        const index=path+'@'+digest;
        const pending=(async()=>{
          const response=await fetch(path+'?v='+digest);
          if(!response.ok)throw new Error('대상 자료를 불러오지 못했습니다.');
          const bytes=await response.arrayBuffer();
          if(await hash(bytes)!==digest)throw new Error('대상 자료가 현재 게시판과 일치하지 않습니다.');
          return JSON.parse(new TextDecoder().decode(bytes));
        })().catch(error=>{if(cache.get(index)===pending)cache.delete(index);throw error});
        cache.set(index,pending);
        if(cache.size>256)cache.delete(cache.keys().next().value);
      }
      return cache.get(path+'@'+digest);
    }
    const manifest=async()=>{
      if(pin.content!==root+'targets/stage4b.json')throw new Error('대상 색인 주소가 올바르지 않습니다.');
      const value=await verified(pin.content,pin.dataset.sha256);
      if(value?.version!==2)throw new Error('대상 색인 형식이 올바르지 않습니다.');
      return value;
    };
    const read=async ([path,digest,selector])=>{
      if(!/^targets\/[a-z0-9-]+\/[a-f0-9]{64}\.json$/.test(path)||!path.endsWith('/'+digest+'.json'))
        throw new Error('대상 자료 주소가 올바르지 않습니다.');
      const value=await verified(root+path,digest);
      if(selector===undefined)return value;
      if(!Object.hasOwn(value,selector))throw new Error('대상 자료에 선택한 항목이 없습니다.');
      return value[selector];
    };
    return {manifest,read};
  }
  function locator(sources,[source,row,column]){
    const [notice,attachment,digest,sheet,url]=sources[source];
    return [notice,attachment,digest,sheet,row,column,url];
  }
  function materialHistory([history,events,locations],sources){
    const fields=values=>Object.fromEntries(values.map(([field,value,ref])=>[materialFields[field],[value,ref]]));
    return {
      history:history.map(([start,end,state,values,event])=>[start,end,state,fields(values),event]),
      events:events.map(([start,end,values,links])=>[start,end,fields(values),links]),
      locations:locations.map(reference=>locator(sources,reference)),
    };
  }
  function decodeExactRow(raw,manifest){
    if(!Array.isArray(raw))return raw;
    const [kind,code,label,spans,detail,events]=raw;
    if(kind==='a'){
      const edition=manifest.material;
      return {namespace:'3074384',label,code,area:'치료재료',state:'품명 관측',source:edition.official_lookup,
        path:'targets/material.html?code='+encodeURIComponent(code),observed:edition.fetched_on_kst,
        rights:edition.rights,locator:[edition.endpoint,code]};
    }
    const item=kind==='m',page=item?'material':'material-class';
    const unpack=reference=>locator(manifest.material_sources,reference);
    const result={namespace:'28658',scope:item?'item':'class',label,area:'치료재료',detail,
      path:'targets/'+page+'.html?code='+encodeURIComponent(code),
      spans:spans.map(([start,end,state,reference])=>[start,end,state,unpack(reference)])};
    if(item)Object.assign(result,{code,events:events.map(([day,end,operation,reference])=>[day,end,operation,unpack(reference)])});
    return result;
  }
  async function exactRows(site,manifest,value){
    const normalized=key(value);
    if(!normalized||Array.from(normalized).length>128)return [];
    const reference=manifest.exact[await exactBucket(normalized)];
    if(!reference)return [];
    const shard=await site.read(reference);
    return (Object.hasOwn(shard,normalized)?shard[normalized]:[]).map(row=>decodeExactRow(row,manifest));
  }
  const identity=row=>JSON.stringify([row.namespace,row.operation,row.scope,row.item_id||row.code||row.label,
    row.namespace==='criterion'?null:row.path]);
  function exactAssignment(row,normalized){
    const namespace=row.namespace,levels={'36723':'billing_code','28658':row.scope,'43592':'classification','36368':'registration'};
    if(namespace==='criterion'){
      if(row.state==='시행 중'&&row.issued_code===normalized)return ['mohw',namespace,'classification','',normalized];
    }else if(Object.hasOwn(levels,namespace)&&row.proof){
      if(namespace==='36723'&&key(row.label)===normalized)return ['mohw',namespace,'classification',row.operation,normalized];
      if(key(row.code||row.label)===normalized)return ['mohw',namespace,levels[namespace],row.operation||'',normalized];
    }
    return null;
  }
  const exactCode=(row,normalized)=>Boolean(row.last&&!row.proof&&
    ['36723','28658','43592','36368'].includes(row.namespace)&&key(row.code||row.label)===normalized);
  const exactRank=row=>row?.assignment_key?2:Number(Boolean(row?.exact_code));
  const selectiveAt=(groups,day)=>groups.filter(([,start,end])=>start<=day&&day<end);
  const selectiveScope=scope=>scope.includes('|')?scope.slice(scope.indexOf('|')+1):scope;
  function selectiveRates(groups){
    const rates=groups.map(([,,,fields])=>String(fields.copay_rate?.[0]??'').trim().replace(/%$/,''));
    const known=new Set(rates.filter(Boolean));
    return {groups,rate:known.size===1&&rates.every(Boolean)?rates[0]:null,conflict:known.size>1};
  }
  const selectiveRateText=({rate,conflict})=>rate!==null?`본인부담률 ${rate}%`:
    conflict?'본인부담률은 적용 범위에 따라 다릅니다.':'본인부담률 확인 불가';
  async function selectiveFields(site,row,day){
    if(row.namespace!=='43592'||!row.detail)return;
    const groups=await site.read(row.detail);
    const matching=selectiveAt(groups,day);
    if(matching.length){
      row.selective=selectiveRates(matching);
      if(matching.length===1)row.fields=matching[0][3];
    }else if(row.last)row.field_locators=selectiveAt(groups,row.last[0])
      .flatMap(([,,,fields])=>Object.values(fields).map(field=>field[1]));
  }
  async function resolve(site,manifest,value,day,{active=()=>true,partial=()=>{},codes=null,routes=[]}={}){
    if(!dates.valid(day))return [];
    const direct=await exactRows(site,manifest,value),tokens=nameKey(value).split(' ');
    const parts=codes||(tokens.length<=8&&tokens.every(knownCode)?tokens:[]);
    if(!active())return [];
    const compound=!direct.length&&parts.length>1;
    const result=new Map();
    const witnesses=[];
    function token(normalized,raw){
      const matches=resolveRows(raw,day);
      if(normalized===key(value)&&normalized!=='38049'&&fee.test(normalized)&&!matches.some(row=>['15021028','28658','3074384'].includes(row.namespace)))
        matches.push({namespace:'fee_lookup',label:normalized.toUpperCase(),path:manifest.fee_lookup,state:'수가기준 공식 조회',area:'행위'});
      witnesses.push(...matches.filter(row=>row.namespace==='36723'&&row.code?.toLowerCase()===normalized));
      for(const row of matches){
        const assignment=exactAssignment(row,normalized),id=identity(row);
        if(assignment)row.assignment_key=assignment;
        else if(exactCode(row,normalized))row.exact_code=true;
        if(exactRank(row)>=exactRank(result.get(id)))result.set(id,row);
      }
    }
    const contexts=compound?(manifest.compound_references||[]).filter(([terms])=>terms.every(key=>parts.includes(key))):[];
    if(compound){
      for(let offset=0;offset<parts.length&&active();){
        const wave=parts.slice(offset,offset+(offset===0?2:3));
        const matches=await Promise.all(wave.map(part=>exactRows(site,manifest,part)));
        if(!active())return [];
        wave.forEach((part,i)=>token(part,matches[i]));
        offset+=wave.length;
        if(offset<parts.length||contexts.length||witnesses.length){
          partial([...result.values()]);
          await new Promise(resolve=>setTimeout(resolve,0));
        }
      }
    }else if(!direct.length&&parts.length===1&&parts[0]!==key(value)){
      token(parts[0],await exactRows(site,manifest,parts[0]));
    }else token(key(value),direct);
    for(const alias of routes){
      if(!active())return [];
      if(alias!==key(value))for(const match of resolveRows(await exactRows(site,manifest,alias),day))
        if(!result.has(identity(match)))result.set(identity(match),match);
    }
    for(const row of witnesses){
      if(!active())return [];
      const linked=(await exactRows(site,manifest,row.label)).filter(result=>result.namespace==='criterion');
      for(const match of resolveRows(linked,day))if(!result.has(identity(match)))result.set(identity(match),match);
    }
    for(const [,codes] of contexts){
      if(!active())return [];
      const matches=await Promise.all(codes.map(code=>exactRows(site,manifest,code)));
      for(const row of resolveRows(matches.flat().filter(row=>row.namespace==='43592'),day)){
        if(!result.has(identity(row)))result.set(identity(row),row);
      }
    }
    for(const row of result.values()){
      if(!active())return [];
      await selectiveFields(site,row,day);
    }
    const ended=row=>Number(row.namespace==='criterion'&&row.state==='종료');
    return [...result.values()].sort((a,b)=>Number(!a.assignment_key)-Number(!b.assignment_key)||
      Number(!a.exact_code)-Number(!b.exact_code)||ended(a)-ended(b));
  }
  const available=(windows,day)=>windows.some(([start,end])=>start<=day&&day<end);
  const mode=(windows,day,chosen)=>['dated','all'].includes(chosen)?chosen:available(windows,day)?'dated':'all';
  function scopeStatus(query,day,sources,routes){
    const byId=new Map(sources.map(row=>[row.id,row]));
    if(query.includes('환산지수')||query.split(' ').includes('38049')){
      const source=byId.get('38049');
      if(source?.status==='not_collected'){
        const year=query.match(/(?<![0-9])20[0-9]{2}(?![0-9])/)?.[0]||day.slice(0,4);
        const url=year==='2026'?'https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100000268180':
          'https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulId=38049&efYd=0';
        return {dependency:'38049',state:'미수록',source_id:'38049',url};
      }
    }
    const source=byId.get('28658');
    if(!query.includes('치료재료')||!source)return null;
    let dependency,state;
    if(query.includes('전체판')&&query.includes('수록')){
      dependency=`material_${day.slice(0,6)}_full_edition`;
      state=available(source.historical_windows||[],day)?'수록':'미수록';
    }else if(['상태','목록','적용'].some(word=>query.includes(word))){
      const member=routes.find(row=>row.namespace==='28658'&&row.scope==='item');
      if(!member)return null;
      state=member.state;
      dependency=`material${state==='시행 중'?'_'+day.slice(0,6):''}_operational_ledger`;
    }else return null;
    return {dependency,state,source_id:'28658',url:source.official_url};
  }
  async function browse(site,manifest,context,current,update){
    const {query,day,mode:scope,filter}=context;
    const active=()=>context===current();
    if(scope==='dated'&&!available(manifest.windows,day))return {rows:[],gap:true,complete:true};
    const gram=Array.from(query).slice(0,3).join('');
    const index=manifest.browse[scope],dictionary=index.grams[await browseBucket(gram)];
    if(!dictionary||!active())return {rows:[],complete:active()};
    const entries=await site.read(dictionary);
    if(!active()||!Object.hasOwn(entries,gram))return {rows:[],complete:active()};
    const slots=entries[gram],pages=await site.read(index.pages);
    if(!active())return {rows:[],complete:false};
    if(!Array.isArray(slots)||!slots.length||!Array.isArray(pages)||
      slots.some((slot,i)=>!Number.isSafeInteger(slot)||slot<0||slot>=pages.length||i>0&&slot<=slots[i-1]))
      throw new Error('품명 색인의 자료 순서가 올바르지 않습니다.');
    const found=new Map(),visited=new Set();
    for(let offset=0;offset<slots.length&&active();){
      const batch=slots.slice(offset,offset+(offset===0?1:4));
      const references=batch.map(slot=>{
        const checksum=pages[slot];
        if(!/^[a-f0-9]{64}$/.test(checksum)||visited.has(checksum))
          throw new Error('품명 색인의 자료 주소가 올바르지 않습니다.');
        visited.add(checksum);
        return ['targets/browse-rows/'+checksum+'.json',checksum];
      });
      const loaded=await Promise.all(references.map(reference=>site.read(reference)));
      if(!active())break;
      for(const rows of loaded){
        if(!Array.isArray(rows)||!rows.length)throw new Error('품명 색인의 자료가 누락됐습니다.');
        for(const [code,name,spans] of rows){
          const status=proof(spans,day);
          if(nameKey(name).includes(query)&&(scope==='all'||status.proof)&&
            (!filter||filter===status.state)&&!found.has(code))found.set(code,{code,name,...status});
        }
      }
      offset+=batch.length;
      update(found,offset,slots.length);
    }
    return {rows:[...found.values()],complete:active()};
  }
  return {unknown,operations,stateName,key,nameKey,dated,input,proof,before,resolveRows,resolve,exactRows,pinned,available,mode,browse,materialHistory,locator,
    selectiveAt,selectiveScope,selectiveRates,selectiveRateText,scopeStatus};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=Stage4b;
