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
