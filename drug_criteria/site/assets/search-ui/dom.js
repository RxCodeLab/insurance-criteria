const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
const facts=(parts,cls='meta')=>{
  const line=el('p',undefined,cls+' facts');
  for(const part of parts.filter(Boolean)){
    if(line.childNodes.length)line.append(' ');
    line.append(typeof part==='string'?el('span',part):part);
  }
  return line;
};
const actionLabels=__ACTION_LABELS__;
const actionLabel=action=>actionLabels[action]??action;
const criterionRevisionDate=record=>[
  record.baseline_date&&!record.notice_url?`${dateLabel(record.baseline_date)} 기준 수록`:'',
  record.effective_date?`${dateLabel(record.effective_date)} 시행`:record.notice_deleted?`${dateLabel(record.notice_deleted)} 삭제`:record.date_note?'해당일 확인 불가':'시행일 미상',
].filter(Boolean).join(', ');
const DATED_KINDS=new Set(['신설','변경','삭제','집행정지','집행정지 해제','변경 전 기준 적용']);
const revisionDateText=record=>record.effective_date&&DATED_KINDS.has(record.action)&&!record.hira_url
  ?record.action==='집행정지'?`${dateLabel(record.effective_date)} 집행정지`:`${dateLabel(record.effective_date)} 시행 (${record.action})`:criterionRevisionDate(record);
const bookSources={hira_onc:'심평원 항암요법',hira_guideline:'심평원 심사지침'};
const sourceName=record=>bookSources[record.series]||(record.hira_url?'심평원 보험인정기준':'보건복지부 고시');
const versionHeader=(record,separator=' ')=>{
  const header=document.createDocumentFragment();
  header.append(el('span',revisionDateText(record),'revision-date'));
  const notice=criterionNoticeHeading(record);
  if(notice&&(!record.hira_url||record.series))header.append(separator,el('span',notice,'revision-date'));
  return header;
};
const noticeLink=(seq,label='국가법령정보센터 원문')=>{const a=el('a',label);const post=/^mohw-(\d+)$/.exec(seq);if(post)a.textContent=label.replace('국가법령정보센터','보건복지부');a.href=post?`https://www.mohw.go.kr/board.es?mid=a10409020000&bid=0026&act=view&list_no=${post[1]}`:`https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=${encodeURIComponent(seq)}`;a.target='_blank';a.rel='noopener';return a};
const officialHiraCriteriaLink=()=>{
  const link=el('a','심평원 보험인정기준');
  link.href='https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrList.do?pgmid=HIRAA030069000410';
  link.target='_blank';link.rel='noopener';
  return link;
};
const officialDrugNoticeLink=()=>{
  const link=el('a','국가법령정보센터 약제 급여기준 고시');
  link.href='https://law.go.kr/LSW/admRulLsInfoP.do?admRulId=37382&efYd=0';
  link.target='_blank';link.rel='noopener';
  return link;
};
const badge=(text,kind)=>{const n=el('span',text,'badge');if(kind)n.dataset.kind=kind;return n};
const detailBuilders=new WeakMap();
function lazyDetails(summary,build,cls){
  const details=el('details',undefined,cls);details.append(summary);
  detailBuilders.set(details,()=>build(details));
  details.addEventListener('toggle',()=>{if(details.open)revealDetails(details)});
  return details;
}
function revealDetails(details){
  details.open=true;
  const build=detailBuilders.get(details);
  detailBuilders.delete(details);
  return build?.();
}
const bodyText=record=>record.body+(record.truncated?TRUNCATED:'');
function paged(section,count,limit,drawOne,moreLabel,list=section,onProgress){
  const more=el('button',undefined,'more');more.type='button';
  let drawn=0;
  const draw=(moveFocus=false)=>{
    const end=Math.min(drawn+limit,count),frag=document.createDocumentFragment();
    let first;
    for(;drawn<end;drawn++){
      const item=drawOne(drawn,frag);
      first??=item||frag.firstElementChild;
    }
    list.insertBefore(frag,list===section?more:null);
    const left=count-drawn;
    onProgress?.(drawn,left);
    if(moveFocus&&first){
      if(first.tagName!=='SUMMARY')first.tabIndex=-1;
      first.focus();
    }
    more.hidden=!left;
    if(left)more.textContent=moreLabel(left.toLocaleString(),Math.min(left,limit).toLocaleString());
  };
  more.addEventListener('click',()=>draw(true));
  section.append(more);
  draw();
}
const SECTION_ORDER=['sec-titles','sec-criteria','sec-stage4b-exact','sec-stage4b-scope','sec-targets','sec-stage4b-material','sec-stage4b-procedure','sec-stage4b-special','sec-hira-products','sec-hira-other','sec-mfds','sec-docs','sec-stage4b-alternates'];
function orderSections(){
  const paired=view?.hiraNamed&&view.products?.permitBrands?.has(view.hiraNamed);
  const rank=node=>{
    if(paired&&node.id==='sec-mfds')return SECTION_ORDER.indexOf('sec-hira-other')-.5;
    if(node.id==='sec-stage4b-exact'&&view?.exactLeads)return -1;
    const index=SECTION_ORDER.indexOf(node.id);
    return index<0?SECTION_ORDER.length:index;
  };
  const nodes=[...root.children];
  const sorted=[...nodes].sort((a,b)=>rank(a)-rank(b));
  if(sorted.every((node,index)=>node===nodes[index]))return;
  sorted.forEach((node,index)=>{if(root.children[index]!==node)root.insertBefore(node,root.children[index]||null)});
}
function placeSection(id,node){
  document.getElementById(id)?.remove();
  if(node)root.append(node);
  orderSections();
  renderStatus();
}
const queryTerms=()=>searchTerms(committedQuery).map(SearchCore.askedName);
const matching=(records,terms)=>(records||[]).filter(record=>terms.some(term=>record.searchFields.some(field=>SearchCore.textIn(field,term))));
// What early.js has asked for is read once; asking again goes to the network.
function askedEarly(url){
  const answer=globalThis.earlyFiles?.get(url);
  globalThis.earlyFiles?.delete(url);
  return answer;
}
const getJson=(url,options)=>(!options&&askedEarly(url)||fetch(url,options)).then(r=>{if(!r.ok)throw new Error(`HTTP ${r.status}`);return r.json()});
