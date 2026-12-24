// The same layout as site/presentation/body.py. tests/test_notice_layout.py keeps the two in step.
const spaceSet=' \\t\\u00a0\\u1680\\u2000-\\u200a\\u202f\\u205f\\u3000',S=`[${spaceSet}]`,koreanMarks='가나다라마바사아자차카타파하';
const lineBreak=/([^\r\n]*)(\r\n|\r(?!\n)|\n|$)/g;
const lineMarkers=['[1-9][0-9]?\\.',`[${koreanMarks}]\\.`,'[1-9][0-9]?\\)',`[${koreanMarks}]\\)`,'\\([1-9][0-9]?\\)',`\\([${koreanMarks}]\\)`]
  .map(pattern=>new RegExp(`^(${S}*)(${pattern})(?=${S}+[^${spaceSet}])`));
const noteMarker=new RegExp(`^(${S}*)([※*○◦•▪-]|주\\))(?=${S}*[^${spaceSet}])`);
const divider=new RegExp(`^${S}*-${S}*(?:아${S}*래|다${S}*음)${S}*-${S}*$`);
const logicPhrase=new RegExp(`(?:(?:모두|동시에)${S}*(?:만족|충족)|(?:중|가운데)${S}*(?:하나|한${S}*가지|[1-9]${S}*(?:가지|개))${S}*이상)`+
  `(?![^\\r\\n.,]{0,20}(?:지${S}*(?:않|못|아니)|아니|없))`,'g');
const sentenceLine=new RegExp(`(?:[.:,;]|경우|(?<!대상)자|함|임|음|것|이상|이하|미만|초과)${S}*$`);
const brokenLine=new RegExp(`(?:[을를은는의와과및]|에서|으로|하여|되어|또는|까지|[~∼].*)${S}*$|(?:생${S}*략|현행과${S}*같음|삭${S}*제)${S}*\\)?${S}*$`);
const wordRun=new RegExp(`[^${spaceSet}]+`,'g'),leadingSpace=new RegExp(`^${S}*`),edgeSpace=new RegExp(`^${S}+|${S}+$`,'g');
const letters=text=>[...text].length,indentOf=text=>text.match(leadingSpace)[0].length,wordsOf=text=>(text.match(wordRun)||[]).join(' ');
const announces=(item,indent)=>indent-item.indent>1||/다음|아래/.test(item.text);
function parentDepth(path,rank,ordinal,indent){
  const nearest=depths=>depths.reduce((best,depth)=>
    Math.abs(path[depth].indent-indent)<=Math.abs(path[best].indent-indent)?depth:best);
  const same=path.flatMap((item,depth)=>item.rank===rank?[depth]:[]);
  const following=same.filter(depth=>path[depth].ordinal+1===ordinal);
  if(following.length)return nearest(following);
  if(ordinal===1){
    const inside=path.findLastIndex(item=>item.indent<indent)+1;
    if(inside&&(!same.length||inside>same.at(-1))&&announces(path[inside-1],indent)){
      if(same.length)return inside;
      const styled=path.findIndex(item=>item.rank>rank);
      return Math.max(inside,styled<0?path.length:styled);
    }
  }
  return same.length?nearest(same):path.findLastIndex(item=>item.rank<rank)+1;
}
function bodyLines(parts){
  const lines=[],path=[];
  parts.forEach((body,part)=>{
    for(const [,text,end] of body.matchAll(lineBreak)){
      if(!text&&!end)continue;
      const line={text,end,kind:'text',level:Math.max(path.length-1,0),marker:null,part,parent:null};
      const rank=lineMarkers.findIndex(pattern=>pattern.test(text)),indent=indentOf(text);
      if(!wordsOf(text))line.kind='gap';
      else if(rank>=0){
        const marker=text.match(lineMarkers[rank]),name=marker[2].replace(/[().]/g,'');
        const ordinal=Number(name)||koreanMarks.indexOf(name)+1;
        path.length=parentDepth(path,rank,ordinal,indent);
        Object.assign(line,{kind:'item',level:path.length,marker,parent:path.at(-1)?.line??null});
        path.push({rank,ordinal,indent,text,line:lines.length});
      }else if(divider.test(text))line.kind='divider';
      else{
        const note=text.match(noteMarker);
        if(note)Object.assign(line,{kind:'note',marker:note});
        if(path.length&&indent<path.at(-1).indent&&(note||indent))
          line.level=Math.max(path.findLastIndex(item=>item.indent<=indent),0);
      }
      lines.push(line);
    }
  });
  const shown=lines.filter(line=>line.kind!=='gap'&&line.kind!=='divider');
  shown.slice(0,-1).forEach((line,index)=>{
    if(line.kind!=='item')return;
    const name=line.text.slice(line.marker[0].length).replace(edgeSpace,''),next=shown[index+1];
    line.heading=Boolean(name)&&letters(name)<=40&&!sentenceLine.test(name)&&!brokenLine.test(name)&&
      (next.kind==='item'?next.level>line.level:next.kind==='note'||indentOf(next.text)>line.marker[1].length);
  });
  return lines;
}
function contentsItems(lines){
  const groups=new Map(),fits=count=>count>=3&&count<=20;
  lines.forEach((line,number)=>{
    if(line.kind==='item')groups.set(line.parent,[...groups.get(line.parent)||[],number]);
  });
  const distinct=group=>new Set(group.map(number=>lines[number].marker[2])).size===group.length;
  const titled=group=>distinct(group)&&2*group.filter(number=>lines[number].heading).length>=group.length;
  const outer=groups.get(null)||[],listed=group=>group.map(number=>[lines[number],0]);
  if(fits(outer.length)&&titled(outer))return listed(outer);
  const inner=new Map(outer.map(number=>[number,groups.get(number)||[]]).filter(([,group])=>group.length>1&&titled(group)));
  if(!distinct(outer)||![...inner.values()].some(group=>fits(group.length)))return [];
  if(outer.length===1)return listed(inner.get(outer[0]));
  const items=outer.flatMap(number=>[[lines[number],0],...(inner.get(number)||[]).map(child=>[lines[child],1])]);
  return fits(items.length)?items:[];
}
function contentsLabel(line){
  const words=wordsOf(line.text);
  if(line.heading||letters(words)<=44)return words;
  const cut=[...words].slice(0,44).join(''),space=cut.lastIndexOf(' ');
  return (space<0?cut:cut.slice(0,space))+' …';
}
let contentsId=0;
function contentsNode(lines){
  const items=contentsItems(lines);
  if(!items.length)return null;
  const nav=el('nav',undefined,'notice-contents'),list=el('ul'),prefix=`search-contents-${++contentsId}`;
  nav.setAttribute('aria-label','이 기준의 항목');
  items.forEach(([line,depth],index)=>{
    line.anchor=`${prefix}-item-${index+1}`;
    const item=el('li');
    if(depth)item.dataset.inner='';
    item.append(jump(contentsLabel(line),line.anchor));
    list.append(item);
  });
  nav.append(el('p','이 기준의 항목'),list);
  return nav;
}
function appendProse(node,text){
  let start=0;
  for(const match of text.matchAll(logicPhrase)){
    node.append(text.slice(start,match.index),el('strong',match[0],'notice-logic'));
    start=match.index+match[0].length;
  }
  node.append(text.slice(start));
}
function linesNode(lines){
  const body=el('pre',undefined,'notice-body');
  for(const {text,end,kind,level,marker,heading,anchor} of lines){
    if(kind==='gap'){body.append(el('span',text+end,'notice-paragraph-gap'));continue}
    const node=el('span',undefined,`notice-line notice-${kind}${heading?' notice-heading':''}`);
    node.dataset.level=Math.min(level,7);
    if(heading){node.setAttribute('role','heading');node.setAttribute('aria-level',Math.min(4+level,6))}
    if(anchor){node.id=anchor;node.tabIndex=-1}
    const space=marker?marker[1]:text.match(leadingSpace)[0];
    if(marker||space)node.append(el('span',space,'notice-space'));
    if(marker)node.append(el('span',marker[2],kind==='note'?'notice-mark':marker[2].endsWith('.')?'notice-clause':'notice-subclause'));
    appendProse(node,text.slice(marker?marker[0].length:space.length));
    node.append(end);
    body.append(node);
  }
  return body;
}
