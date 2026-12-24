const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {createHash}=require('node:crypto');
const {page,settled,criterion}=require('./search-ui-helpers.js');
const Stage4b=require('../drug_criteria/site/assets/stage4b-core.js');

const renderer=fs.readFileSync(require.resolve('../drug_criteria/site/assets/stage4b-page.js'),'utf8');
const descendants=node=>node.children.flatMap(child=>typeof child==='object'?[child,...descendants(child)]:[]);
const tag=(node,name)=>descendants(node).filter(child=>child.tagName===name);
const locator=(row,column)=>['2025-22',2,'digest','별표 2',row,column,'https://www.law.go.kr/example'];
const item=(code,name)=>({namespace:'3074384',code,label:name,path:'targets/material.html?code='+code});
const edition={fee_lookup:'https://www.data.go.kr/fee',material_lookup:'https://www.data.go.kr/material',windows:[],exact:{},
  material:{source:'심평원',fetched_on_kst:'20261212',rights:'공공누리',official_lookup:'https://www.data.go.kr/3074384'}};

function targetPage(path,params,overrides={},siteOverrides={}){
  const {run,nodes,document,element}=page();
  const host=element('div'),heading=element('h1');
  host.dataset.targetPage=path;
  nodes.set('#stage4b-content',host);
  nodes.set('#stage4b-heading',heading);
  nodes.set('meta[name="search-stage4b"]',{dataset:{sha256:'fixture'}});
  const nav=[element('a'),element('a')];
  const select=document.createElement;
  document.createElement=name=>{
    const node=select(name);
    Object.defineProperty(node,'lastChild',{get:()=>node.children.at(-1)});
    if(name==='select')Object.defineProperty(node,'options',{get:()=>node.children});
    return node;
  };
  const site={manifest:async()=>edition,read:async()=>[],...siteOverrides};
  const stage={...Stage4b,pinned:()=>site,exactRows:async()=>[],...overrides};
  const input=new URLSearchParams(params);
  const location=new URL('https://test.invalid/targets/'+path+'.html?'+input);
  const launch=run('(stage,location,nav,day)=>{const Stage4b=stage;'+
    'const sessionStorage={getItem:()=>null,setItem(){}}; const coverageDate={current:()=>day,onChange:fn=>fn(day)};'+
    'const history={replaceState:(_,__,url)=>{location.href=url.href}};'+
    'const ordinaryQuery=document.querySelectorAll; document.querySelectorAll=key=>key===".stage4b-page nav a"?nav:ordinaryQuery(key);'+
    renderer+'}');
  launch(stage,location,nav,input.get('date')||'20261212');
  return {host,location};
}

function criterionRow(label,state,checked){
  return {namespace:'criterion',state,label,checked_through:checked,domain:'행위',effective:'20200101',
    notice:'2020-1',path:'criteria/revision.html',official_url:'https://www.law.go.kr/example',
    ...(state==='종료'?{last:[checked,'시행 중',[]]}:{})};
}

test('a parent link requires pinned criterion evidence and preserves operation and date',async()=>{
  for(const [code,operation,evidence] of [
    ['자14-1가','diagnosis',true],['자14-1가','korean_medicine',true],['가10-1가','diagnosis',false],
  ]){
    const calls=[];
    const parent={namespace:'criterion',revisions:[{title_display:'티눈제거술',valid_from:'20230701',
      valid_to:null,unverified_from:null,kind:'operative',proof:[{checked_through:'20261212'}],
      page_path:'criteria/corn.html',revision_id:'c4f39aa09c4dae7c'}]};
    const {host}=targetPage('procedure',{code,operation,date:'20261212'},{
      resolve:async()=>[],
      exactRows:async (_,__,key)=>{calls.push(key);return evidence?[parent]:[{namespace:'15077713'}]},
    });
    await settled();
    assert.deepEqual(calls,[evidence?'자14-1':'가10-1']);
    const parentLink=tag(host,'A').find(a=>a.textContent.includes('상위 분류'));
    if(evidence){
      assert.match(host.textContent,/운영 영역의 적용 여부/);
      const query=new URL(parentLink.href,'https://test.invalid/targets/').searchParams;
      assert.equal(query.get('code'),'자14-1');
      assert.equal(query.get('operation'),operation);
      assert.equal(query.get('date'),'20261212');
    }else{
      assert.equal(parentLink,undefined);
      assert.doesNotMatch(host.textContent,/분류번호로 확인한 보건복지부 기준/);
    }
  }
});

test('the optional parent shard can fail independently and only its retry adds a verified link',async()=>{
  let rejectParent;
  const missing=new Promise((resolve,reject)=>{rejectParent=reject;});
  let attempts=0;
  const parent={namespace:'criterion',revisions:[{title_display:'티눈제거술',valid_from:'20230701',
    kind:'operative',proof:[{checked_through:'20261212'}],
    page_path:'criteria/corn.html',revision_id:'c4f39aa09c4dae7c'}]};
  const {host}=targetPage('procedure',{code:'자14-1가',operation:'diagnosis',date:'20261212'},{
    resolve:async()=>[criterionRow('확인된 자14-1가 기준','시행 중','20261212'),
      {namespace:'15077713',operation:'diagnosis',detail:['statistics'],review_year:2025,released:'20260713',
        source:'https://www.data.go.kr/statistics'}],
    exactRows:async (_,__,key)=>{
      assert.equal(key,'자14-1');
      return ++attempts===1?missing:[parent];
    },
  },{read:async()=>[['N0143','자14-1가','제9장','티눈제거술',6564]]});
  await settled();
  for(const word of ['확인된 자14-1가 기준','N0143','수가 코드 조회 안내'])assert.match(host.textContent,new RegExp(word));
  assert.doesNotMatch(host.textContent,/상위 분류의 고시 기준 보기/);
  rejectParent(new Error('parent shard only'));
  await settled();
  assert.match(host.textContent,/상위 분류 고시 근거를 불러오지 못했습니다/);
  assert.match(host.textContent,/확인된 자14-1가 기준/);
  assert.match(host.textContent,/N0143/);
  assert.doesNotMatch(host.textContent,/상위 분류의 고시 기준 보기|대상 자료를 불러오지 못했습니다/);
  tag(host,'BUTTON').find(button=>button.textContent==='상위 분류 근거 다시 조회').fire('click');
  await settled();
  const parentLink=tag(host,'A').find(anchor=>anchor.textContent.includes('상위 분류의 고시 기준 보기'));
  assert.match(parentLink.href,/code=%EC%9E%9014-1&operation=diagnosis&date=20261212$/);
  assert.match(host.textContent,/N0143/);
  assert.doesNotMatch(host.textContent,/상위 분류 고시 근거를 불러오지 못했습니다/);
});
test('both shared-code operations render the same qualified criterion and count only operative proof',async()=>{
  const active=criterionRow('현재 기준','시행 중','20261212');
  const ended=criterionRow('종료 기준','종료','20231231');
  for(const operation of ['diagnosis','korean_medicine']){
    const {host}=targetPage('procedure',{code:'가2',operation},{resolve:async()=>[ended,active]});
    await settled();
    assert.match(host.textContent,/시행 중 1건 · 확인 기준일 2026-12-12/);
    assert.match(host.textContent,/종료 · 2023-12-31까지 시행 중 확인/);
    assert.match(host.textContent,/운영 영역의 적용 여부/);
    assert.deepEqual(tag(host,'LI').map(node=>tag(node,'A')[0].textContent),['현재 기준','종료 기준']);
  }
  const {host}=targetPage('procedure',{code:'가2',operation:'diagnosis'},{resolve:async()=>[ended]});
  await settled();
  assert.match(host.textContent,/시행 중 0건/);
  assert.doesNotMatch(host.textContent,/확인 기준일/);
  assert.match(host.textContent,/마지막 시행 근거 2023-12-31/);
});

test('selective scope and code cite their own columns and the rate expires',async()=>{
  const fields={printed_code:['250650',locator(75,4)],
    code_name:['뇌색전방어기구 거치술용 기구',locator(75,5)],copay_rate:[80,locator(75,6)]};
  for(const day of ['20260706','20261212']){
    const result=day==='20260706'?{proof:['20250201','20261209','selective',locator(75,4)]}:
      {last:['20261208','선별급여 목록 근거',locator(75,4)]};
    const {host}=targetPage('selective-material',{code:'250650',date:day},{
      resolve:async()=>[{namespace:'43592',scope:'class',state:'선별급여 목록 근거',detail:['selective'],...result}],
    },{read:async()=>[['scope','20250201','20261209',fields]]});
    await settled();
    if(day==='20260706'){
      assert.match(host.textContent,/뇌색전방어기구 거치술용 기구/);
      assert.match(host.textContent,/구분 근거 · .*행 75 · 열 5/);
      assert.match(host.textContent,/코드 근거 · .*행 75 · 열 4/);
      assert.match(host.textContent,/본인부담률 80%/);
      assert.ok(tag(host,'P').some(p=>p.textContent==='보건복지부 선별급여 목록 (43592)'));
    }else{
      const summary=tag(host,'P').find(p=>p.className==='stage4b-state');
      const directProof=tag(summary,'A').find(anchor=>anchor.textContent==='마지막 확인 근거');
      assert.equal(directProof.href,locator(75,4)[6]);
      assert.match(summary.textContent,/2026-12-08/);
      assert.match(host.textContent,/마지막 확인의 항목별 근거/);
      assert.match(host.textContent,/구분 · .*행 75 · 열 5/);
      assert.doesNotMatch(host.textContent,/80%|뇌색전방어기구 거치술용 기구/);
    }
  }
});

for(const [label,rates,summary] of [
  ['agreed',[80,'80%'],'본인부담률 80%'],
  ['conflicting',[50,90],'본인부담률은 적용 범위에 따라 다릅니다.'],
]){
  test('selective detail and compound result list both groups with '+label+' rates',async()=>{
    const code='250010',day='20230101';
    const groups=['초음파절삭기','혈전제거 카테터'].map((name,i)=>[
      'annex2:selective|적용'+(i+1),'20220301','20250701',{
        printed_code:[code,locator(10+i,2)],
        code_name:[name,locator(10+i,3)],
        copay_rate:[rates[i],locator(10+i,4)],
      },
    ]);
    const row={namespace:'43592',scope:'class',label:code,state:'선별급여 목록 근거',
      path:'targets/selective-material.html?code='+code,detail:['selective'],
      proof:['20220301','20250701','selective',locator(10,2)]};
    const {host}=targetPage('selective-material',{code,date:day},{
      resolve:async()=>[row],
    },{read:async()=>groups});
    await settled();
    const {run}=page();
    const render=run('(stage,row)=>{globalThis.Stage4b=stage;return stage4bSection("selective","선별급여",[row])}');
    const section=render(Stage4b,{...row,selective:Stage4b.selectiveRates(groups)});
    const notices=tag(section,'SPAN').filter(node=>node.className==='nowrap');
    assert.equal(notices.length,6);
    assert.ok(notices.every(node=>node.textContent==='제2025-22호'));
    for(const rendered of [host,section]){
      assert.equal(rendered.textContent.split(summary).length-1,rendered===section&&label==='agreed'?3:1);
      if(label==='conflicting'&&rendered===host)assert.doesNotMatch(rendered.textContent,/50%|80%|90%/);
      if(rendered===section)for(const [scope,,,fields] of groups)
        assert.match(rendered.textContent,new RegExp('적용 범위 '+Stage4b.selectiveScope(scope)+'( ·|,) 본인부담률 '+fields.copay_rate[0]));
      for(let i=0;i<groups.length;i++){
        assert.match(rendered.textContent,new RegExp('적용 범위 적용'+(i+1)));
        assert.match(rendered.textContent,new RegExp(groups[i][3].code_name[0]));
        for(const column of [2,3,4]){
          const address=locator(10+i,column)[6];
          assert.ok(tag(rendered,'A').some(a=>a.href===address&&new RegExp('행 '+(10+i)+'( ·)? 열 '+column).test(a.textContent)));
        }
      }
    }
  });
}

test('material names can wrap in active and historical rows while numeric amounts stay together',async()=>{
  const name='TRACOE VARIO LOW PRESSURE CUFFED TRACHEOSTOMY TUBE WITHOUT FENESTRATION AND ADJUSTABLE NECK FLANGE';
  const ref=locator(75,5);
  const fields={name:[name,0],amount:[123456,0]};
  const payload={history:[['20200601','20200701','active',fields,0],['20200501','20200601','active',fields,0]],
    locations:[ref],events:[]};
  const {host}=targetPage('material',{code:'K4360010',date:'20200601'},{
    resolve:async()=>[{namespace:'28658',scope:'item',state:'시행 중',detail:['material'],proof:['20200601','20200701','active',ref]}],
    materialHistory:()=>payload,
  });
  await settled();
  const fieldRows=tag(host,'P').filter(node=>node.className==='stage4b-field');
  assert.equal(fieldRows.filter(node=>node.textContent.includes(name)).length,2);
  assert.ok(fieldRows.flatMap(node=>tag(node,'SPAN')).every(node=>node.textContent!==name));
  assert.equal(fieldRows.flatMap(node=>tag(node,'SPAN')).filter(node=>node.className==='stage4b-token'&&node.textContent==='123456원').length,2);
});

test('dated browse recovery clears the stale status and explains the change',async()=>{
  const contexts=[];
  const {host,location}=targetPage('material',{q:'catheter',date:'20261212',mode:'dated',status:'시행 중'},{
    browse:async (_,__,context)=>{
      contexts.push(context);
      return context.mode==='dated'?{gap:true,complete:true}:{rows:[{code:'D0001010',name:'Catheter',state:Stage4b.unknown}],complete:true};
    },
  });
  await settled();
  tag(host,'BUTTON').find(node=>node.textContent==='전체 품목명에서 검색').fire('click');
  await settled();
  assert.deepEqual(contexts.map(({mode,filter})=>[mode,filter]),[['dated','시행 중'],['all','']]);
  assert.equal(location.searchParams.has('status'),false);
  assert.equal(location.searchParams.get('mode'),'all');
  assert.match(host.textContent,/진료일 상태 필터를 해제했습니다/);
  assert.match(host.textContent,/검색 결과 1건/);
});

test('browse ranges show only displayed rows until completion and preserve partial status after failure',async()=>{
  for(const fail of [false,true]){
    let finish;
    const pending=new Promise(resolve=>{finish=resolve});
    const snapshots=[];
    const {host}=targetPage('material',{q:'catheter',mode:'all'},{
      browse:async (_,__,context,current,update)=>{
        const matches=new Map();
        for(let i=0;i<65;i++){
          if([1,32,64].includes(i)){
            update(matches);
            snapshots.push(host.textContent);
          }
          const code=String(i);
          matches.set(code,{code,name:'Catheter '+code,state:Stage4b.unknown});
        }
        await pending;
        if(fail)throw new Error('missing later shard');
        return {rows:[...matches.values()],complete:true};
      },
    });
    await settled();
    assert.equal(snapshots.length,3);
    assert.match(snapshots[0],/1–1건 표시 · 더 불러오는 중/);
    assert.match(snapshots[1],/1–32건 표시 · 더 불러오는 중/);
    assert.match(snapshots[2],/1–32건 표시 · 더 불러오는 중/);
    assert.ok(snapshots.every(text=>!text.includes('건 중')));
    finish();
    await settled();
    if(fail){
      assert.match(host.textContent,/1–32건 표시 · 일부 결과/);
      assert.doesNotMatch(host.textContent,/건 중/);
    }else assert.match(host.textContent,/65건 중 1–32건 표시/);
  }
});

test('an exact material code has a dated result and suppresses name-miss recovery',async()=>{
  for(const hit of [true,false]){
    const {host}=targetPage('material',{q:'D0001010',mode:'all',date:'20261212'},{
      browse:async()=>({rows:[],complete:true}),
      exactRows:async()=>hit?[item('D0001010','SUTURE WIRE')]:[],
    });
    await settled();
    if(hit){
      const link=tag(host,'A').find(a=>a.textContent.includes('D0001010'));
      assert.match(link.href,/code=D0001010&date=20261212$/);
      assert.match(link.textContent,/SUTURE WIRE/);
      assert.match(host.textContent,/품목명 일치 0건/);
      assert.doesNotMatch(host.textContent,/코드를 입력하세요/);
    }else assert.match(host.textContent,/코드를 입력하세요/);
  }
});

test('a dated exact material link is available while the first name read is pending',{timeout:3000},async()=>{
  let finishNames,startNames,startExact;
  const pendingNames=new Promise(resolve=>{finishNames=resolve});
  const nameRead=new Promise(resolve=>{startNames=resolve});
  const exactRead=new Promise(resolve=>{startExact=resolve});
  const hash=text=>createHash('sha256').update(text).digest('hex');
  const exactHash=hash('d0001010');
  const exactBucket=exactHash.slice(0,2)+Math.floor(parseInt(exactHash[2],16)/8);
  const nameBucket=(parseInt(hash('d00').slice(0,2),16)%64).toString(16).padStart(2,'0');
  const {host}=targetPage('material',{q:'D0001010',date:'20261212',mode:'all'},{exactRows:Stage4b.exactRows},{
    manifest:async()=>({...edition,exact:{[exactBucket]:['exact']},browse:{all:{grams:{[nameBucket]:['directory']}}}}),
    read:async ([part])=>{
      if(part==='directory'){
        startNames();
        return pendingNames;
      }
      assert.equal(part,'exact');
      startExact();
      return {d0001010:[item('D0001010','SUTURE WIRE')]};
    },
  });
  await Promise.all([nameRead,exactRead]);
  await settled();
  try{
    const exact=tag(host,'A').find(anchor=>anchor.textContent.includes('SUTURE WIRE'));
    assert.match(exact.href,/code=D0001010&date=20261212$/);
    assert.match(host.textContent,/품명 자료를 찾는 중입니다/);
  }finally{
    finishNames({});
  }
  await settled();
  assert.match(host.textContent,/품목명 일치 0건/);
});

test('the real eight-letter name query retains its result or date gap when only the exact shard fails',async()=>{
  for(const mode of ['all','dated']){
    let rejectExact;
    const missing=new Promise((resolve,reject)=>{rejectExact=reject;});
    let attempts=0;
    const {host}=targetPage('material',{q:'catheter',date:'20261212',mode},{
      browse:async (_,__,context,current,update)=>{
        assert.equal(context.query,'catheter');
        if(mode==='dated')return {gap:true,complete:true};
        const rows=Array.from({length:40},(_,i)=>({code:String(i),name:'CATHETER '+i,state:Stage4b.unknown}));
        update(new Map([[rows[0].code,rows[0]]]));
        return {rows,complete:true};
      },
      exactRows:async (_,__,key)=>{
        assert.equal(key,'catheter');
        return ++attempts===1?missing:[];
      },
    });
    await settled();
    const outcome=mode==='all'?/검색 결과 40건.*40건 중 1–32건 표시/:/이 진료일의 확인된 품명 자료가 없습니다.*전체 품목명에서 검색/;
    assert.match(host.textContent,outcome);
    rejectExact(new Error('exact shard only'));
    await settled();
    assert.match(host.textContent,outcome);
    assert.match(host.textContent,/품목 코드 조회 자료를 불러오지 못했습니다/);
    assert.doesNotMatch(host.textContent,/품명 자료를 모두 불러오지 못했습니다|1–32건 표시 · 일부 결과/);
    tag(host,'BUTTON').find(button=>button.textContent==='품목 코드 다시 조회').fire('click');
    await settled();
    assert.equal(attempts,2);
    assert.match(host.textContent,outcome);
    assert.doesNotMatch(host.textContent,/품목 코드 조회 자료를 불러오지 못했습니다/);
  }
});

test('a name-shard failure leaves the independent exact code link available in both scopes',async()=>{
  for(const mode of ['all','dated']){
    for(const q of ['catheter','D0001010']){
      const {host}=targetPage('material',{q,date:'20261212',mode},{
        browse:async ()=>{throw new Error('name shard only');},
        exactRows:async (_,__,key)=>{
          assert.equal(key,q.toLowerCase());
          return q==='D0001010'?[item(q,'SUTURE WIRE')]:[];
        },
      });
      await settled();
      assert.match(host.textContent,/품명 자료를 모두 불러오지 못했습니다/);
      assert.doesNotMatch(host.textContent,/품목 코드 조회 자료를 불러오지 못했습니다/);
      const exact=tag(host,'A').find(anchor=>anchor.textContent.includes('SUTURE WIRE'));
      if(q==='D0001010')assert.match(exact.href,/code=D0001010&date=20261212$/);
      else assert.equal(exact,undefined);
    }
  }
});

test('ranked criteria lead supplemental targets in both result blocks and jumps',async()=>{
  const {nodes,run}=page('?q=20260101',url=>url==='search-index.json'?[criterion]:[]);
  await settled();
  const testTargets=run(`
    const supplemental=el('section');supplemental.id='sec-stage4b-procedure';root.prepend(supplemental);
    view.stage4bCounts=[['sec-stage4b-procedure','행위 대상',1]];orderSections();renderStatus();supplemental`);
  const ranked=nodes.get('#results').children.findIndex(node=>node.id==='sec-criteria');
  assert.ok(ranked>=0&&ranked<nodes.get('#results').children.indexOf(testTargets));
  assert.deepEqual(nodes.get('#result-counts').children.slice(0,2).map(link=>link.href),
    ['#sec-criteria','#sec-stage4b-procedure']);
});

test('selective qualifiers appear alongside their own source columns in home results',()=>{
  const {run}=page();
  const render=run('(stage,rows)=>{globalThis.Stage4b=stage;return stage4bSection("selective","선별급여",rows)}');
  const rows=[75,76].map((line,i)=>({namespace:'43592',label:String(250650+i),state:'선별급여 목록 근거',fields:{
    copay_rate:[80,locator(line,6)],
    code_name:['뇌색전방어기구 거치술용 '+(i?'GUIDE WIRE':'기구'),locator(line,5)],
  }}));
  const section=render(Stage4b,rows);
  const links=tag(section,'A').filter(a=>a.textContent.startsWith('구분'));
  assert.deepEqual(links.map(a=>a.textContent),[
    '구분 뇌색전방어기구 거치술용 기구 제2025-22호 행 75 열 5',
    '구분 뇌색전방어기구 거치술용 GUIDE WIRE 제2025-22호 행 76 열 5',
  ]);
  assert.equal(links[0].href,locator(75,5)[6]);
  assert.equal(tag(section,'A').filter(a=>a.textContent==='본인부담률 80%').length,2);
});

test('S0435 renders the dated decision 39 lead and a mixed result keeps it once at the first notice',async()=>{
  for(const day of ['20261212','20261213']){
    const {nodes,document,run}=page('?q=S0435&date='+day,()=>[],{useDateController:true});
    const root=nodes.get('#results'),create=document.createElement;
    const queryAll=document.querySelectorAll;
    document.querySelectorAll=selector=>selector==='[data-notice-current]'
      ?descendants(root).filter(node=>'noticeCurrent' in node.dataset):queryAll(selector);
    document.createElement=name=>{
      const node=create(name);
      node.closest=selector=>{
        if(selector!=='[data-current-scope]')return null;
        let parent=node;
        while(parent&&!('currentScope' in parent.dataset))parent=parent.parentElement;
        return parent;
      };
      return node;
    };
    const render=run(`row=>{
      root.append(stage4bSection('sec-stage4b-material','치료재료 대상',[row]));
      renderStatus();
    }`);
    const [row]=Stage4b.resolveRows([{namespace:'criterion',area:'치료재료',revisions:[{
      title_display:'SEEG Electrode',kind:'operative',domain:'치료재료',valid_from:'20221101',
      notice_number:'2022-248',official_url:'https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=2100000215506',
      page_path:'criteria/seeg.html',revision_id:'8732d8065f91e8cb',proof:[{checked_through:'20261212'}],
    }]}],day);
    render(row);
    assert.equal(row.state,day==='20261212'?'시행 중':'해당일 확인 불가');
    await settled();
    const lead=()=>descendants(root).filter(node=>node.id==='notice-current-lead');
    assert.equal(lead().length,1);
    assert.equal(lead()[0].textContent,"고시 원문에 '현행이 아닙니다'로 나와도 이 기준은 2026-\u206012-\u206012까지 변경 없이 시행 중임을 확인했습니다.");
    assert.match(lead()[0].parentElement.textContent,/SEEG Electrode.*제2022-248호 이후 변경 없음.*출처/);
    if(day==='20261213')assert.match(lead()[0].parentElement.textContent,/해당일 확인 불가.*2026-12-12까지 시행 중 확인/);

    const ranked=run(`()=>{
      const section=el('section');section.id='sec-criteria';
      const list=el('ul'),row=el('li'),notice=el('span',' 이후 변경 없음');
      row.dataset.currentScope='';
      row.append(noticeLink('2023','보건복지부 고시'),notice);
      Object.assign(notice.dataset,{noticeCurrent:'',eligible:'true',checked:'20261209'});
      list.append(row);section.append(el('h2','급여기준'),list);root.prepend(section);
      renderStatus();return row;
    }`)();
    await settled();
    assert.equal(lead().length,1);
    assert.equal(lead()[0].parentElement,ranked);
    assert.match(lead()[0].textContent,/2026-\u206012-\u206009까지/);
  }
});


test('the rendered catheter browser pages through its last row in both scopes',async()=>{
  for(const [date,mode,pages] of [['20210115','dated',129],['20261211','all',295]]){
    const state=mode==='dated'?'시행 중':Stage4b.unknown;
    const rows=Array.from({length:65},(_,i)=>({code:'D'+i,name:'Catheter '+i,state}));
    const {host}=targetPage('material',{q:'catheter',date,mode},{
      browse:async (_,__,context,current,update)=>{
        assert.equal(context.mode,mode);
        update(new Map(rows.map(row=>[row.code,row])),pages,pages);
        return {rows,complete:true};
      },
    },{manifest:async()=>({...edition,windows:[['20210101','20210201']]})});
    await settled();
    const section=host.firstElementChild,more=section.children.find(node=>node.id==='material-more');
    assert.equal(section.dataset.browsePages,String(pages));
    assert.equal(section.dataset.browseState,'ready');
    const list=section.children.find(node=>node.className==='stage4b-list');
    assert.equal(list.children.length,32);
    more.fire('click');
    assert.equal(list.children.length,64);
    more.fire('click');
    assert.ok(more.hidden);
    assert.equal(list.children.length,65);
    const final=list.children.at(-1);
    assert.equal(final.dataset.browseState,state);
    assert.equal(final.firstElementChild.textContent,'Catheter 64 · D64');
    assert.match(final.firstElementChild.href,new RegExp('material.html\\?code=D64&date='+date+'$'));
  }
});

test('a row last proven before the care date ends with a link to that date',()=>{
  const {run}=page();
  const render=run('(stage,row)=>{globalThis.Stage4b=stage;view={query:"v193"};return stage4bSection("special","산정특례",[row])}');
  const row={namespace:'36368',label:'V193',state:'해당일 확인 불가',source:'https://www.law.go.kr/x',last:['20261208','산정특례 목록 근거',null]};
  const links=descendants(render(Stage4b,row)).filter(node=>node.tagName==='A');
  assert.equal(links[0].textContent,'출처');
  assert.equal(links.at(-1).textContent,'2026-12-08 확인 내용 보기');
  assert.equal(links.at(-1).href,'?q=v193&date=20261208');
  const proven=descendants(render(Stage4b,{...row,last:null,proof:['20261201','20261209',null]}));
  assert.ok(!proven.some(node=>/확인 내용 보기/.test(node.textContent)));
});

test('the last confirmed date link keeps the active filter',()=>{
  const {run}=page('?area=산정특례');
  const render=run('(stage,row)=>{globalThis.Stage4b=stage;view={query:"v193"};return stage4bSection("special","산정특례",[row])}');
  const link=tag(render(Stage4b,{namespace:'36368',label:'V193',state:'해당일 확인 불가',
    last:['20261208','산정특례 목록 근거',null]}),'A').at(-1);
  const params=new URLSearchParams(link.href);
  assert.deepEqual([params.get('q'),params.get('date'),params.get('area')],['v193','20261208','산정특례']);
});

test('the section link row scrolls for keyboard focus only, so a tap on a clipped link still opens it',()=>{
  const {nodes}=page();
  const press=keyboard=>{
    const target={scrolled:false,matches:selector=>selector===':focus-visible'&&keyboard,scrollIntoView(){this.scrolled=true}};
    nodes.get('#result-counts').fire('focusin',{target});
    return target.scrolled;
  };
  assert.equal(press(true),true);
  assert.equal(press(false),false);
});

test('a code row keeps its state, its dates and its links on separate lines',()=>{
  const {run}=page();
  const render=run('(stage,row)=>{globalThis.Stage4b=stage;view={query:"v193"};return stage4bSection("special","산정특례",[row])}');
  const item=tag(render(Stage4b,{namespace:'36368',label:'V193',state:'해당일 확인 불가',source:'https://www.law.go.kr/x',
    last:['20261208','산정특례 목록 근거',null]}),'LI')[0];
  assert.deepEqual(item.children.map(node=>node.textContent),
    ['V193','해당일 확인 불가 보건복지부 산정특례','2026-12-08까지 산정특례 목록 근거 확인','출처2026-12-08 확인 내용 보기']);
  assert.equal(item.children[1].children[0].className,'coverage-state');
  assert.equal(item.children.at(-1).className,'row-links');
});

test('a state already named in the source label is not printed again',()=>{
  const {run}=page();
  const render=run('(stage,row)=>{globalThis.Stage4b=stage;view={query:"s0435"};return stage4bSection("procedure","행위 자료",[row])}');
  const line=row=>tag(render(Stage4b,{operation:'medical',...row}),'LI')[0].children[1].textContent;
  assert.equal(line({namespace:'15021028',label:'S0435',state:'수가 코드 관측'}).split('심평원 수가 코드').length,2);
  assert.match(line({namespace:'15077713',label:'자473가',state:'심사년도 통계'}),/심평원 행위 통계.*심사년도 통계/);
});
