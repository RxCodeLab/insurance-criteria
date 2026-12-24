(()=>{
  const host=document.getElementById('stage4b-content');
  const heading=document.getElementById('stage4b-heading');
  const pin=document.querySelector('meta[name="search-stage4b"]');
  const site=Stage4b.pinned('../',pin);
  const params=new URLSearchParams(location.search);
  const code=params.get('code')||'';
  const operation=params.get('operation')||'';
  const labels={name:'품명',specification:'규격',billing_unit:'단위',manufacturer:'제조사',material:'재질',
    supplier:'수입·공급업체',amount:'상한금액',rate:'본인부담률',class_code:'중분류 코드',class_name:'중분류명',
    printed_code:'중분류 코드',code_name:'구분',list_group:'별표',copay_rate:'본인부담률',
    target:'대상',listed_codes:'상병코드',registration_period:'등록기간'};
  const changes={new:'신설',change:'변경',suspension:'급여중지',suspend:'급여중지',resume:'급여중지 해제',delete:'삭제'};
  let current=null;
  const elem=(tag,text,cls)=>{
    const node=document.createElement(tag);
    if(typeof text==='string'&&cls!=='stage4b-token'){
      const tokens=text.split(/(\b[0-9]{4}-[0-9]{2}-[0-9]{2}\b|제[0-9]{4}-[0-9]+호|\b[0-9][0-9,]*(?:건|원|%))/);
      tokens.forEach((token,index)=>{
        if(token)node.append(index%2?elem('span',token,'stage4b-token'):token);
      });
    }else if(text!==undefined)node.textContent=text;
    if(cls)node.className=cls;
    return node;
  };
  const iso=CoverageDate.iso;
  function updateNav(day){
    if(!CoverageDate.valid(day))return;
    const [home,browse]=document.querySelectorAll('.stage4b-page nav a');
    home.href='../index.html?date='+day;
    browse.href='material.html?date='+day;
    for(const anchor of [home,browse])anchor.dataset.pinnedCareDate='';
  }
  function link(label,path){
    const node=elem('a',label);
    node.href=/^https:\/\//.test(path)?path:'../'+path;
    if(/^(targets|criteria)\//.test(path))node.dataset.pinnedCareDate='';
    return node;
  }
  const target=(page,id,day,scope='')=>Stage4b.dated('targets/'+page+'.html?code='+encodeURIComponent(id)+
    (scope?'&operation='+encodeURIComponent(scope):''),day);
  function block(title){
    const node=elem('section',undefined,'stage4b-section');
    node.append(elem('h2',title));
    return node;
  }
  function status(row){
    return Stage4b.stateName(row.state)+(row.last?` · ${iso(row.last[0])}까지 ${row.last[1]} 확인`:'');
  }
  function source(locator){
    const [notice,attachment,,sheet,row,column,url]=locator;
    const title=[notice&&'제'+notice+'호',attachment!==null&&attachment!==undefined&&'첨부 '+attachment,
      sheet!==null&&sheet!==undefined&&'표 '+sheet,row!==null&&row!==undefined&&'행 '+row,
      column!==null&&column!==undefined&&'열 '+column].filter(Boolean).join(' · ');
    const node=url?link('',url):elem('span');
    title.split(' · ').forEach((part,index)=>{
      if(index)node.append(' · ');
      node.append(elem('span',part,'stage4b-token'));
    });
    return node;
  }
  function sourceProof(row){
    const last=row.proof||row.last;
    return last?source(last[2]):null;
  }
  function details(title,rows,locations,day){
    const section=elem('details');
    section.append(elem('summary',title));
    for(const [field,[value,reference]] of Object.entries(rows)){
      const label=labels[field];
      if(!label)continue;
      const line=elem('p',label+' ', 'stage4b-field');
      if(field==='class_code')line.append(link(value,target('material-class',value,day)));
      else if(field==='amount'||field==='rate'){
        const unit=field==='amount'?'원':String(value).endsWith('%')?'':'%';
        line.append(elem('span',String(value)+unit,'stage4b-token'));
      }else line.append(String(value));
      const locator=locations[reference];
      if(locator)line.append(' · ',source(locator));
      section.append(line);
    }
    return section;
  }
  function lookupRetry(container,message,label,retry){
    const button=elem('button',label);
    button.type='button';
    button.addEventListener('click',retry);
    container.replaceChildren(message,' ',button);
  }
  function focusRow(list,index){
    const row=list.children[index];
    if(row){row.tabIndex=-1;row.focus()}
  }
  function progress(element,shown,total){
    element.textContent=shown?`${total.toLocaleString('ko-KR')}건 중 1–${shown.toLocaleString('ko-KR')}건 표시`:'';
  }
  async function itemPage(manifest,context,rows){
    const {day}=context;
    const observation=rows.find(row=>row.namespace==='3074384');
    const mohw=rows.find(row=>row.namespace==='28658'&&row.scope==='item');
    heading.textContent=observation?`${observation.label} · ${code}`:code;
    const edition=manifest.material;
    const api=block('심평원 공개 품명');
    if(!observation)api.append(elem('p','수록된 품명 없음'));
    api.append(elem('p',`출처 ${edition.source} · 확인일 ${iso(edition.fetched_on_kst)} · ${edition.rights}`,'meta'),
      link('공공데이터포털 3074384',edition.official_lookup),' · ',link('심평원 치료재료 목록 조회 ↗',manifest.material_lookup));
    const history=block('진료일 급여 근거');
    history.append(elem('p',mohw?.state||Stage4b.unknown,'stage4b-state'));
    if(mohw?.proof){
      const evidence=elem('p',`보건복지부 고시 · ${iso(Stage4b.before(mohw.proof[1]))}까지 확인 · `,'meta');
      evidence.append(source(mohw.proof[2]));
      history.append(evidence);
    }
    for(const [effective,,operation,locator] of mohw?.announcements||[]){
      if(effective!==day)continue;
      const announcement=elem('p',`${iso(effective)} 시행 예고 · ${changes[operation]||operation} · `,'stage4b-state');
      announcement.append(source(locator));
      history.append(announcement);
    }
    if(mohw){
      const payload=Stage4b.materialHistory(await site.read(mohw.detail),manifest.material_sources);
      const proofDay=mohw.proof?Stage4b.before(mohw.proof[1]):mohw.last?.[0];
      if(proofDay){
        if(mohw.last){
          const proof=elem('p',`마지막 확인 근거 · ${iso(proofDay)}까지 ${mohw.last[1]} 확인 · `);
          proof.append(source(mohw.last[2]));
          const previous=payload.history.find(([start,end])=>start<=proofDay&&proofDay<end);
          const classCode=previous?.[3]?.class_code?.[0];
          if(classCode)proof.append(' · ',link(`${iso(proofDay)} 당시 중분류 ${classCode}`,target('material-class',classCode,proofDay)));
          history.append(proof);
        }
      }
      const active=payload.history.filter(([start,end])=>start<=day&&day<end);
      for(const [start,,state,fields,event] of active){
        const row=elem('article');
        row.append(elem('p',`${iso(start)} 시행 · ${Stage4b.proof([[start,'99991231',state]],day).state} · `));
        row.lastChild.append(source(payload.locations[event]));
        const evidence=details('품목 항목과 근거',fields,payload.locations,day);
        evidence.open=true;
        row.append(evidence);
        history.append(row);
      }
      for(const [start,end,fields,events] of payload.events){
        if(!end&&start===day)continue;
        const stated=!end||day<start;
        const wrapper=elem('article');
        wrapper.append(elem('h3',`${iso(start)} 시행 ${stated?'예고':'· 별지 변경 근거'}`));
        for(const [kind,reference] of events){
          const row=elem('p',(changes[kind]||kind)+' · ');
          row.append(source(payload.locations[reference]));
          wrapper.append(row);
        }
        if(!stated&&day<end){
          const evidence=details('품목 항목과 근거',fields,payload.locations,day);
          evidence.open=true;
          wrapper.append(evidence);
        }
        history.append(wrapper);
      }
      const previous=payload.history.filter(row=>!active.includes(row)).reverse();
      if(previous.length){
        const list=elem('details');list.append(elem('summary','과거 고시 근거 '+previous.length+'건'));
        for(const [start,end,state,fields,event] of previous){
          const line=elem('p',`${iso(start)}부터 ${iso(end)} 전까지 · ${Stage4b.proof([[start,end,state]],start).state} · `);
          line.append(source(payload.locations[event]));
          const classCode=fields.class_code?.[0];
          const on=Stage4b.before(end);
          if(classCode)line.append(' · ',link(`${iso(on)} 당시 중분류 ${classCode}`,target('material-class',classCode,on)));
          list.append(line,details('과거 품목 항목',fields,payload.locations,on));
        }
        history.append(list);
      }
    }
    history.append(link('보건복지부 치료재료 목록 고시 (28658)', 'https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288936'));
    return [history,api];
  }
  async function classPage(context,rows,selective){
    const {day}=context;
    heading.textContent=code;
    const match=rows.find(row=>row.namespace===(selective?'43592':'28658')&&row.scope==='class');
    const section=block(selective?'선별급여 목록':'보건복지부 중분류 배정');
    const statusLine=elem('p',match?status(match):Stage4b.unknown,'stage4b-state');
    section.append(statusLine);
    if(!match)return [section];
    const locator=sourceProof(match);
    if(selective&&match.last)statusLine.append(' · ',link('마지막 확인 근거',match.last[2][6]));
    if(locator&&!selective)section.append(locator);
    if(selective){
      const publication=elem('p',undefined,'meta');
      publication.append(link('보건복지부 선별급여 목록 (43592)',
        'https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000288992'));
      section.append(publication);
      const groups=await site.read(match.detail);
      const selection=Stage4b.selectiveRates(Stage4b.selectiveAt(groups,day));
      if(selection.groups.length)statusLine.append(' · ',Stage4b.selectiveRateText(selection));
      for(const [scope,start,,fields] of selection.groups){
        section.append(elem('h3',fields.code_name?.[0]||code),elem('p','적용 범위 '+Stage4b.selectiveScope(scope),'meta'));
        const basis=elem('p',`${iso(start)} 시행 · 코드 근거 · `);
        basis.append(source(fields.printed_code[1]));
        if(fields.code_name){
          const scopeProof=elem('p','구분 근거 · ','meta');
          scopeProof.append(source(fields.code_name[1]));
          section.append(scopeProof);
        }
        section.append(basis);
        if(fields.copay_rate){
          const rateProof=elem('p','본인부담률 근거 · ','meta');
          rateProof.append(source(fields.copay_rate[1]));
          section.append(rateProof);
        }
        const sectionFields=elem('ul');
        for(const [field,[value,proof]] of Object.entries(fields)){
          if(!labels[field]||['copay_rate','code_name','printed_code'].includes(field))continue;
          const item=elem('li',labels[field]+' '+value+' · ');
          item.append(source(proof));
          sectionFields.append(item);
        }
        section.append(sectionFields);
      }
      if(match.last){
        const prior=groups.filter(([,start,end])=>start<=match.last[0]&&match.last[0]<end);
        const evidence=elem('details');
        evidence.append(elem('summary',`${iso(match.last[0])} 마지막 확인의 항목별 근거`));
        for(const [, , ,fields] of prior)for(const [field,[,loc]] of Object.entries(fields)){
          if(!labels[field])continue;
          const entry=elem('p',labels[field]+' · ');
          entry.append(source(loc));evidence.append(entry);
        }
        if(prior.length)section.append(evidence);
      }
      return [section];
    }
    const proofDay=match.proof?day:match.last?.[0];
    if(!proofDay)return [section];
    const list=elem('ul',undefined,'stage4b-list');
    const button=elem('button','품목 더 보기');
    button.type='button';
    const shown=elem('p',undefined,'meta');shown.setAttribute('role','status');
    section.append(elem('p',`${iso(proofDay)} 기준 품목 · 보건복지부 고시 (28658)`,'meta'),shown,list,button);
    const references=match.detail.filter(([,first,last])=>first<=proofDay&&proofDay<last);
    let slot=0;
    async function next(limit=references.length,focus=false){
      const initial=list.children.length;
      const stop=slot+limit;
      button.disabled=true;
      try{
        let count=0;
        while(slot<references.length&&slot<stop&&count<24){
          const rows=await site.read(references[slot++][0]);
          if(context!==current)return;
          for(const [start,end,state,id,name,proof] of rows){
            if(!(start<=proofDay&&proofDay<end))continue;
            const item=elem('li');
            item.append(link(name+' · '+id,target('material',id,proofDay)),` · ${Stage4b.proof([[start,end,state]],proofDay).state} · `,source(Stage4b.locator(context.manifest.material_sources,proof)));
            list.append(item);count++;
          }
        }
        button.hidden=slot===references.length;
        const displayed=list.children.length;
        shown.textContent=`1–${displayed.toLocaleString('ko-KR')}건 표시`+
          (focus&&displayed>initial?` · ${(displayed-initial).toLocaleString('ko-KR')}건 추가`:'');
        button.textContent='품목 더 보기';
        if(focus&&list.children.length>initial)focusRow(list,initial);
        else if(focus&&button.hidden){shown.tabIndex=-1;shown.focus()}
      }catch{
        button.textContent='자료를 불러오지 못했습니다. 다시 시도';
        slot=Math.max(0,slot-1);
      }finally{button.disabled=false}
    }
    button.addEventListener('click',()=>next(references.length,true));
    await next(1);
    if(list.children.length<24&&slot>0&&slot<references.length)
      setTimeout(()=>{if(context===current&&!button.disabled)next()},0);
    return [section];
  }
  async function procedurePage(context,rows){
    const {day,manifest}=context;
    heading.textContent=code||'행위 대상';
    const stats=rows.find(row=>row.namespace==='15077713'&&row.operation===operation&&row.detail);
    const criteria=rows.filter(row=>row.namespace==='criterion')
      .sort((a,b)=>Number(b.state==='시행 중')-Number(a.state==='시행 중'));
    const sections=[];
    const reference=block('분류번호로 확인한 보건복지부 기준');
    const parent=code.match(/^[가-힣][0-9]{1,4}(?:-[0-9]+)?/)?.[0];
    const note=JSON.parse(document.querySelector('meta[name="reviewed-procedure-notes"]')?.content||'{}')[code];
    const canFollow=parent&&parent!==code&&!note?.direct_only;
    if(criteria.length||canFollow){
      reference.append(elem('p','고시의 분류번호를 기준으로 찾은 참고 기준입니다. 진료·한방 등 운영 영역의 적용 여부는 고시에서 확인하세요.','meta'));
      if(criteria.length){
        const active=criteria.filter(row=>row.state==='시행 중');
        const checks=active.map(row=>row.checked_through).filter(Boolean).sort();
        const historical=active.length?null:criteria.map(row=>row.last?.[0]).filter(Boolean).sort().at(-1);
        reference.append(elem('p',`시행 중 ${active.length}건`+
          (checks.length===active.length&&checks.length?` · 확인 기준일 ${iso(checks[0])}`:''),'stage4b-state'));
        if(historical)reference.append(elem('p',`마지막 시행 근거 ${iso(historical)}`,'meta'));
        const list=elem('ul',undefined,'stage4b-list');
        let leadPlaced=false;
        for(const row of criteria){
          const item=elem('li');
          const meta=elem('p',undefined,'meta');
          meta.append(link(row.notice?`보건복지부 고시 제${row.notice}호`:'보건복지부 고시 원문',row.official_url));
          meta.append(` · ${row.domain} · `,row.effective?elem('span',iso(row.effective)+' 시행','stage4b-token'):'',
            ' · ',elem('span',status(row)),row.current_notice?' · 이후 변경 없음':'');
          if(note?.history_label&&row.state!=='시행 중')meta.prepend(note.history_label);
          item.append(link(row.label,row.path));
          if(!leadPlaced&&row.current_notice&&CoverageDate.valid(row.checked_through)){
            item.append(elem('p',CoverageDate.currentNoticeLine(row.checked_through),'meta'));
            leadPlaced=true;
          }
          item.append(meta);
          if(row.predecessor)item.append(link('이전 기준',row.predecessor));
          if(row.successor)item.append(link('후속 기준',row.successor));
          list.append(item);
        }
        reference.append(list);
      }
      if(note?.follow_from&&day>=note.follow_from){
        const independent=elem('p','고시 기준 검색에서 후속 개정을 확인할 수 있습니다. 대상 연결은 검증 범위까지만 표시합니다. ','meta');
        independent.append(link(code+' 급여기준 검색',
          Stage4b.dated('index.html?q='+encodeURIComponent(code)+'#sec-criteria',day)));
        reference.append(independent);
      }
      if(criteria.length)sections.push(reference);
      if(canFollow){
        const slot=elem('div');
        const result=elem('p',undefined,'meta');
        result.setAttribute('role','status');
        reference.append(result);
        if(!criteria.length)sections.push(slot);
        async function loadParent(){
          result.replaceChildren();
          try{
            const candidates=await Stage4b.exactRows(site,manifest,parent);
            if(context!==current)return;
            const verified=Stage4b.resolveRows(candidates.filter(row=>row.namespace==='criterion'),day).length>0;
            if(verified)result.append(link(parent+' 상위 분류의 고시 기준 보기',target('procedure',parent,day,operation)));
            else if(!criteria.length)slot.replaceChildren();
          }catch{
            if(context!==current)return;
            lookupRetry(result,'상위 분류 고시 근거를 불러오지 못했습니다.','상위 분류 근거 다시 조회',loadParent);
          }
          if(!criteria.length&&result.children.length)slot.replaceChildren(reference);
        }
        loadParent();
      }
    }
    const assignment=elem('p','진료일 적용 수가 목록 미수록 · ','meta');
    assignment.append(link('심평원 수가 코드 조회 안내 · 직접 확인 ↗',manifest.fee_lookup));
    const witnesses=rows.filter(row=>row.namespace==='36723'&&row.operation===operation);
    if(witnesses.length){
      const history=elem('details');history.append(elem('summary','해당 분류번호의 고시 근거 (36723)'));
      for(const row of witnesses){
        const item=elem('p',`${row.code} · ${row.label} · ${status(row)} · `);
        const proof=sourceProof(row);
        if(proof)item.append(proof);
        else if(row.spans?.length)item.append(source(row.spans[0][3]));
        history.append(item);
      }
      sections.push(history);
    }
    if(stats){
      const statistics=block('행위 통계 분류');
      const records=await site.read(stats.detail);
      const exact=records.filter(row=>row[1]===code);
      const listed=exact.length&&!stats.root?exact:records;
      statistics.append(elem('p',`${Stage4b.operations[operation]} · ${stats.review_year} 심사년도 · ${iso(stats.released)} 공개 · ${listed.length.toLocaleString('ko-KR')}건`),
        link('건강보험심사평가원 통계 원자료 (15077713)',stats.source),
        elem('p','통계 심사년도 자료입니다. 진료일의 급여 적용과 수가는 해당 고시와 공식 조회에서 확인하세요.','meta'),
        assignment);
      const list=elem('ul',undefined,'stage4b-list'),count=elem('p',undefined,'meta');
      count.setAttribute('role','status');
      const more=elem('button');more.type='button';
      let offset=0;
      const page=(focus=false)=>{
        const initial=offset;
        for(const [fee,cls,chapter,name,line] of listed.slice(offset,offset+24)){
          const item=elem('li');
          item.append(elem('strong',fee,'stage4b-token'),' · ',name,
            elem('div',`${cls} · ${chapter} · CSV ${line}행`,'meta'));
          for(const [scope,witnessCode,classification,witnessDay,notice] of manifest.procedure_witnesses||[]){
            if(scope===operation&&witnessCode===fee&&classification!==code)
              item.append(link(`${classification} 고시 근거 · ${iso(witnessDay)} · 제${notice}호`,
                target('procedure',classification,day,scope)));
          }
          list.append(item);
        }
        offset=list.children.length;
        progress(count,offset,listed.length);
        const remaining=listed.length-offset;
        more.hidden=!remaining;
        more.textContent=`통계 행 ${Math.min(remaining,24)}건 더 보기`;
        if(focus)focusRow(list,initial);
      };
      more.addEventListener('click',()=>page(true));
      statistics.append(count,list,more);page();
      sections.push(statistics);
    }else{
      sections.push(assignment,elem('p','수록된 통계 분류 없음','meta'));
    }
    return sections;
  }
  function browser(manifest){
    const section=elem('section',undefined,'stage4b-section');
    const form=elem('form');
    const query=elem('input');query.type='search';query.id='material-q';query.name='q';query.value=params.get('q')||'';
    const options=elem('select');options.id='material-mode';
    for(const [value,label] of [['dated','진료일 근거 있음'],['all','전체 품목명']]){
      const option=elem('option',label);option.value=value;options.append(option);
    }
    const filter=elem('select');filter.id='material-status';
    for(const [value,label] of [['','모든 상태'],['시행 중','시행 중'],['급여중지','급여중지'],['별지 근거','별지 근거'],[Stage4b.unknown,Stage4b.unknown]]){
      const option=elem('option',label);option.value=value;filter.append(option);
    }
    const submit=elem('button','찾기');submit.type='submit';
    for(const [label,input] of [['품목명',query],['검색 범위',options],['진료일 상태',filter]]){
      const labelNode=elem('label',label);labelNode.htmlFor=input.id;form.append(labelNode,input);
    }
    form.append(submit);
    const scopeHelp=elem('p','전체 품목명은 심평원이 공개한 품명입니다. 진료일 근거 있음은 그 날짜의 보건복지부 고시에서 확인한 품명입니다.','meta');
    scopeHelp.id='material-mode-help';options.setAttribute('aria-describedby',scopeHelp.id);
    const filterNote=elem('p',undefined,'meta');filterNote.setAttribute('role','status');
    const scopeSummary=elem('p',undefined,'meta');
    const recovery=elem('p',undefined,'meta');
    const shown=elem('p',undefined,'meta');shown.setAttribute('role','status');
    const summary=elem('p');summary.setAttribute('role','status');
    const list=elem('ul',undefined,'stage4b-list');
    const more=elem('button','결과 더 보기');more.type='button';more.hidden=true;more.id='material-more';
    const exact=elem('p');
    exact.setAttribute('role','status');
    section.append(scopeHelp,form,filterNote,exact,scopeSummary,summary,recovery,shown,list,more);
    host.replaceChildren(section);
    let chosen=params.get('mode')||sessionStorage.getItem('stage4b-material-mode')||'',visible=32,matches=[],loadState='loading';
    filter.value=params.get('status')||'';
    function draw(items,day){
      let count=0;
      for(const item of items){
        if(count>=visible)break;
        if(count++<list.children.length)continue;
        const row=elem('li');
        Object.assign(row.dataset,{browseCode:item.code,browseName:item.name,browseState:item.state,
          browseProof:JSON.stringify(item.proof||null),browseLast:JSON.stringify(item.last||null)});
        row.append(link(item.name+' · '+item.code,target('material',item.code,day)),
          elem('span',status(item),'meta'));
        list.append(row);
      }
    }
    function display(){
      draw(matches.values(),current.day);
      const count=matches.size??matches.length;
      const remaining=count-list.children.length;
      if(loadState==='ready')progress(shown,list.children.length,count);
      else{
        const displayed=list.children.length;
        shown.textContent=displayed?`1–${displayed.toLocaleString('ko-KR')}건 표시 · `+
          (loadState==='failed'?'일부 결과':'더 불러오는 중'):'';
      }
      more.hidden=remaining<=0;
      section.dataset.browseState=loadState;
      more.textContent=`결과 ${Math.min(remaining,32)}건 더 보기`;
    }
    more.addEventListener('click',()=>{
      if(!current)return;
      const initial=list.children.length;visible+=32;display();focusRow(list,initial);
    });
    let timer;
    async function search(day,feedback=''){
      clearTimeout(timer);
      options.value=Stage4b.mode(manifest.windows,day,chosen);
      const unknown=Array.from(filter.options).find(option=>option.value===Stage4b.unknown);
      if(unknown)unknown.disabled=options.value==='dated';
      if(filter.value===Stage4b.unknown&&unknown?.disabled){
        filter.value='';
        filterNote.textContent='진료일 근거 있음으로 바꾸면서 해당일 확인 불가 필터를 해제했습니다.';
      }else filterNote.textContent=feedback;
      const context={query:Stage4b.nameKey(query.value),day,mode:options.value,filter:filter.value,build:pin.dataset.sha256};
      current=context;
      const url=new URL(location.href);
      for(const [name,value] of [['q',query.value.trim()],['mode',chosen],['status',filter.value]]){
        if(value)url.searchParams.set(name,value);else url.searchParams.delete(name);
      }
      history.replaceState(null,'',url);
      visible=32;matches=[];loadState='loading';section.dataset.browseState=loadState;section.dataset.browsePages='0';list.replaceChildren();exact.replaceChildren();recovery.replaceChildren();shown.textContent='';more.hidden=true;
      if(!CoverageDate.valid(day)){summary.textContent='진료일을 확인해 주세요.';return}
      updateNav(day);
      scopeSummary.textContent=context.mode==='all'?'검색 범위 · 심평원 전체 품목명':`검색 범위 · ${iso(day)} 고시 품명`;
      const hasProof=Stage4b.available(manifest.windows,day);
      const gap=hasProof?'':' · 해당일 확인 불가';
      summary.textContent='품명 자료를 찾는 중입니다.';
      const codeQuery=/^[a-z0-9]{8,9}$/.test(context.query);
      let codeState=codeQuery?'pending':'miss',exactStarted=false;
      function showNameTotal(){
        if(loadState!=='ready')return;
        const running=matches.filter(row=>row.state==='시행 중').length;
        const stopped=matches.filter(row=>row.state==='급여중지').length;
        const fields=matches.filter(row=>row.state==='별지 근거').length;
        const gaps=matches.filter(row=>row.state===Stage4b.unknown).length;
        const nameOnly=codeState==='match'||!matches.length&&codeState!=='miss';
        summary.textContent=`${nameOnly?'품목명 일치':'검색 결과'} ${matches.length.toLocaleString('ko-KR')}건`+
          (running?` · 시행 중 ${running.toLocaleString('ko-KR')}건`:'')+
          (stopped?` · 급여중지 ${stopped.toLocaleString('ko-KR')}건`:'')+
          (fields?` · 별지 근거 ${fields.toLocaleString('ko-KR')}건`:'')+
          (gaps?` · 해당일 확인 불가 ${gaps.toLocaleString('ko-KR')}건`:gap);
        recovery.textContent=!matches.length&&codeState==='miss'?'품목명을 줄여 다시 찾거나 확인한 품목 코드를 입력하세요.':'';
      }
      async function loadExact(){
        exact.replaceChildren();
        codeState='pending';
        showNameTotal();
        try{
          const rows=await Stage4b.exactRows(site,manifest,context.query);
          if(context!==current)return;
          const materials=rows.filter(row=>row.path?.startsWith('targets/material.html?'));
          const item=materials.find(row=>row.namespace==='3074384')||materials[0];
          if(item){
            const name=item.label===item.code?'':' · '+item.label;
            exact.append(link('품목 코드 '+item.code+name,target('material',item.code,day)));
          }
          codeState=item?'match':'miss';
        }catch{
          if(context!==current)return;
          codeState='failed';
          lookupRetry(exact,'품목 코드 조회 자료를 불러오지 못했습니다.','품목 코드 다시 조회',loadExact);
        }
        showNameTotal();
      }
      function startExact(){
        if(context!==current||!codeQuery||exactStarted)return;
        exactStarted=true;
        loadExact();
      }
      // Letter-only queries keep their first name wave within the request budget.
      if(codeQuery&&/[0-9]/.test(context.query))startExact();
      try{
        const result=await Stage4b.browse(site,manifest,context,()=>current,(found,pages)=>{
          if(context!==current)return;
          matches=found;section.dataset.browsePages=String(pages);
          display();
          summary.textContent='일부 결과'+gap;
          startExact();
        });
        if(context!==current||!result.complete)return;
        if(result.gap){
          summary.textContent='해당일 확인 불가 · 이 진료일의 확인된 품명 자료가 없습니다.';
          const widen=elem('button','전체 품목명에서 검색');widen.type='button';
          widen.addEventListener('click',()=>{
            const cleared=Boolean(filter.value);
            filter.value='';
            setMode('all',cleared?'전체 품목명에서 검색하도록 진료일 상태 필터를 해제했습니다.':'');
            query.focus();
          });
          recovery.append(widen);
          return;
        }
        matches=result.rows;
        loadState='ready';
        display();
        showNameTotal();
      }catch{
        if(context!==current)return;
        loadState='failed';
        display();
        summary.textContent=(list.children.length?'일부 결과 · ':'')+'품명 자료를 모두 불러오지 못했습니다. 다시 찾아 주세요.';
      }finally{
        startExact();
      }
    }
    const refresh=()=>search(coverageDate.current());
    form.addEventListener('submit',event=>{event.preventDefault();refresh()});
    query.addEventListener('input',()=>{
      current=null;summary.textContent='품명 자료를 찾는 중입니다.';list.replaceChildren();more.hidden=true;exact.replaceChildren();
      clearTimeout(timer);timer=setTimeout(refresh,180);
    });
    options.addEventListener('change',()=>{
      setMode(options.value);
    });
    function setMode(mode,feedback){
      chosen=mode;sessionStorage.setItem('stage4b-material-mode',chosen);search(coverageDate.current(),feedback);
    }
    filter.addEventListener('change',refresh);
    coverageDate.onChange(search);
  }
  site.manifest().then(manifest=>{
    const page=host.dataset.targetPage;
    if(page==='material'&&!code){browser(manifest);return}
    coverageDate.onChange(async day=>{
      const context={day,manifest};current=context;
      host.replaceChildren(elem('p','대상 자료를 불러오는 중입니다.'));
      if(!CoverageDate.valid(day)){host.replaceChildren();return}
      try{
        const rows=await Stage4b.resolve(site,manifest,code,day);
        if(context!==current)return;
        const content=page==='material'?await itemPage(manifest,context,rows):
          page==='material-class'||page==='selective-material'?await classPage(context,rows,page==='selective-material'):
          await procedurePage(context,rows);
        if(context===current){
          host.replaceChildren(...content);
          updateNav(day);
        }
      }catch{
        if(context===current)host.replaceChildren(elem('p','대상 자료를 불러오지 못했습니다. 새로고침해 주세요.'));
      }
    });
  }).catch(()=>host.replaceChildren(elem('p','대상 색인을 불러오지 못했습니다. 새로고침해 주세요.')));
})();
