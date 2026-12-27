const assert=require('node:assert/strict');
const test=require('node:test');
const {compare}=require('../drug_criteria/site/assets/revision-diff-core.js');

test('revision differences mark changed lines and omit identical table rows',()=>{
  const before={prose:['공통\n기존 <조건>\n검사 | 3회\n기간 | 6개월'],rows:[
    {caption:'산정 기준',cells:['대상','횟수']},{caption:'산정 기준',cells:['외래','3회']},
  ]};
  const after={prose:['공통\n새 <조건>\n검사 | 3회\n기간 | 3개월'],rows:[
    {caption:'산정 기준',cells:['대상','횟수']},{caption:'산정 기준',cells:['외래','5회']},
  ]};
  const diff=compare(before,after);
  assert.deepEqual(diff.prose,[{kind:'edit',text:'새 <조건>',parts:[{kind:'del',text:'기존'},{kind:'ins',text:'새'},{kind:'same',text:'<조건>'}]}]);
  assert.deepEqual(diff.rows.map(row=>[row.kind,row.cells]),[
    ['del',['기간','6개월']],['ins',['기간','3개월']],['del',['외래','3회']],['ins',['외래','5회']],
  ]);
  assert.deepEqual(compare(after,after),{prose:[],rows:[]});
});

test('a reworded line marks only its changed words, and lines that share little stay apart',()=>{
  const prose=lines=>({prose:[lines.join('\n')],rows:[]});
  const long='중등도에서 중증의 활동성 류마티스관절염 성인 환자에게 투여 시 요양급여를 인정함';
  const {prose:found}=compare(prose(['가. 대상',long,'나. 기간','삭제되는 문장입니다']),prose(['가. 대상','새로 들어온 줄',long.replace('성인','18세 이상'),'나. 기간','전혀 다른 내용']));
  assert.deepEqual(found.map(({kind,text})=>[kind,text]),[['ins','새로 들어온 줄'],['edit',long.replace('성인','18세 이상')],['del','삭제되는 문장입니다'],['ins','전혀 다른 내용']]);
  assert.deepEqual(found[1].parts.filter(({kind})=>kind!=='same'),[{kind:'del',text:'성인'},{kind:'ins',text:'18세 이상'}]);
  // Both wordings can be read back whole.
  for(const [other,line] of [['ins',long],['del',long.replace('성인','18세 이상')]])
    assert.equal(found[1].parts.filter(({kind})=>kind!==other).map(({text})=>text).join(' '),line);
});

test('a clause that moved to another number is not shown as another rule',()=>{
  const prose=lines=>({prose:[lines.join('\n')],rows:[]});
  const shown=(before,after)=>compare(prose(before),prose(after)).prose.map(({kind,text})=>[kind,text]);
  const copay='허가사항 범위를 초과하여 아래와 같은 경우에는 약값 전액을 환자가 부담토록 함.';
  const covered='허가사항 범위를 초과하여 아래와 같은 기준으로 투여 시 요양급여를 인정함.';
  assert.deepEqual(shown([`2. ${copay}`],[`2. ${covered}`,`3. ${copay}`]),[['ins',`2. ${covered}`],['edit',`3. ${copay}`]]);
  assert.deepEqual(shown(['나. 10mg 경구제'],['나. 20mg 경구제','다. 10mg 경구제']),[['ins','나. 20mg 경구제'],['edit','다. 10mg 경구제']]);
});

test('a sentence that only breaks at another place has not changed',()=>{
  const prose=lines=>({prose:[lines.join('\n')],rows:[]});
  assert.deepEqual(compare(prose(['6개월 이상 지속되는 만 4세 이상의 만성 중증 판상건선 환자로','다음 조건을 충족하는 경우']),
    prose(['6개월 이상 지속되는 만 4세 이상의','만성 중증 판상건선 환자로 다음 조건을 충족하는 경우'])).prose,[]);
  const {prose:found}=compare(prose(['6개월 이상 지속되는 만성 중증 판상건선 환자로','다음 조건을 충족하는 경우']),
    prose(['6개월 이상 지속되는 만성 중증 판상건선 환자로 다음 조건을 모두 충족하는 경우']));
  assert.deepEqual(found.map(({kind,parts})=>[kind,parts.filter(part=>part.kind!=='same')]),[['edit',[{kind:'ins',text:'모두'}]]]);
});

test('a comparison that was opened before its script arrived is filled once',()=>{
  const fs=require('node:fs'),vm=require('node:vm');
  const node=tag=>({tag,textContent:'',children:[],append(...items){this.children.push(...items)},
    get childElementCount(){return this.children.length}});
  const article=text=>({dataset:{title:'기준'},matches:()=>true,
    querySelector:()=>({textContent:text}),querySelectorAll:()=>[]});
  const run=open=>{
    let toggle;
    const current=article('새 문장'),before=article('이전 문장');
    const panel={...node('details'),open,dataset:{diffPrevious:'r1'},closest:()=>current,
      addEventListener:(type,callback)=>{toggle=callback}};
    Object.defineProperty(panel,'childElementCount',{get(){return this.children.length}});
    panel.children.push(node('summary'));
    const document={querySelectorAll:()=>[panel],createElement:node,getElementById:()=>({closest:()=>before})};
    const read=name=>fs.readFileSync(require.resolve(`../drug_criteria/site/assets/${name}`),'utf8');
    vm.runInNewContext(read('revision-diff-core.js')+read('revision-diff.js'),{document});
    return {panel,toggle};
  };
  const opened=run(true);
  assert.equal(opened.panel.children.length,2);
  opened.toggle();
  assert.equal(opened.panel.children.length,2);
  const closed=run(false);
  assert.equal(closed.panel.children.length,1);
  closed.panel.open=true;closed.toggle();
  assert.equal(closed.panel.children.length,2);
});
