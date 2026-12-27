// The same layout as site/presentation/body.py. tests/test_notice_layout.py keeps the two in step.
const spaceSet=' \\t\\u00a0\\u1680\\u2000-\\u200a\\u202f\\u205f\\u3000',S=`[${spaceSet}]`,koreanMarks='가나다라마바사아자차카타파하';
const lineBreak=/([^\r\n]*)(\r\n|\r(?!\n)|\n|$)/g;
const lineMarkers=['[1-9][0-9]?\\.',`[${koreanMarks}]\\.`,'[1-9][0-9]?\\)',`[${koreanMarks}]\\)`,'\\([1-9][0-9]?\\)',`\\([${koreanMarks}]\\)`]
  .map(pattern=>new RegExp(`^(${S}*)(${pattern})(?=${S}+[^${spaceSet}])`));
const noteMarker=new RegExp(`^(${S}*)([※*○◦•▪-]|주\\))(?=${S}*[^${spaceSet}])`);
const divider=new RegExp(`^${S}*-${S}*(?:아${S}*래|다${S}*음)${S}*-${S}*$`);
const logicPhrase=new RegExp(`(?:(?:모두|동시에)${S}*(?:만족|충족)|(?:중|가운데)${S}*(?:하나|한${S}*가지|[1-9]${S}*(?:가지|개))${S}*이상)`+
  `(?![^\\r\\n.,]{0,20}(?:지${S}*(?:않|못|아니)|아니|없))`,'gu');
const sentenceLine=new RegExp(`(?:[.:,;]|경우|(?<!대상)자|함|임|음|것|이상|이하|미만|초과)${S}*$`);
const brokenLine=new RegExp(`(?:[을를은는의와과및]|에서|으로|하여|되어|또는|까지|[~∼][^\\r\\n]*)${S}*$|(?:생${S}*략|현행과${S}*같음|삭${S}*제)${S}*\\)?${S}*$`);
const wordRun=new RegExp(`[^${spaceSet}]+`,'g'),leadingSpace=new RegExp(`^${S}*`),edgeSpace=new RegExp(`^${S}+|${S}+$`,'g');
const letters=text=>[...text].length,wordsOf=text=>(text.match(wordRun)||[]).join(' ');
const indentOf=text=>[...text.match(leadingSpace)[0]].reduce((width,space)=>width+(space==='\u3000'?2:1),0);
function bodyLines(parts){
  const lines=[];
  parts.forEach((body,part)=>{
    for(const [,text,end] of body.matchAll(lineBreak)){
      if(!text&&!end)continue;
      const line={text,end,kind:'text',marker:null,rank:null,indent:indentOf(text),part};
      const rank=lineMarkers.findIndex(pattern=>pattern.test(text));
      if(!wordsOf(text))line.kind='gap';
      else if(rank>=0)Object.assign(line,{kind:'item',rank,marker:text.match(lineMarkers[rank])});
      else if(divider.test(text))line.kind='divider';
      else if(noteMarker.test(text))Object.assign(line,{kind:'note',marker:text.match(noteMarker)});
      lines.push(line);
    }
  });
  const shown=lines.filter(line=>line.kind!=='gap'&&line.kind!=='divider');
  shown.slice(0,-1).forEach((line,index)=>{
    if(line.kind!=='item')return;
    const name=line.text.slice(line.marker[0].length).replace(edgeSpace,''),next=shown[index+1];
    line.heading=Boolean(name)&&letters(name)<=40&&!sentenceLine.test(name)&&!brokenLine.test(name)&&next.rank!==line.rank&&
      (next.kind==='note'||next.indent>line.indent||next.kind==='item'&&next.rank>line.rank);
  });
  return lines;
}
function contentsItems(lines){
  const items=lines.filter(line=>line.kind==='item'),fits=count=>count>=3&&count<=20;
  if(!items.length)return [];
  const rank=Math.min(...items.map(line=>line.rank));
  if(items[0].rank!==rank)return [];
  const ordinal=line=>{const name=line.marker[2].replace(/[().]/g,'');return Number(name)||koreanMarks.indexOf(name)+1};
  const running=group=>group.every((line,index)=>ordinal(line)===index+1);
  const titled=group=>2*group.filter(line=>line.heading).length>=group.length;
  const outer=items.filter(line=>line.rank===rank),plain=group=>group.map(line=>[line,0]);
  if(!running(outer))return [];
  if(fits(outer.length)&&titled(outer))return plain(outer);
  const inner=[];
  for(const line of items){
    const group=inner.at(-1);
    if(line.rank===rank)inner.push([]);
    else if(!group.length||line.rank===group[0].rank)group.push(line);
    else if(line.rank<group[0].rank)return [];
  }
  const listed=inner.map(group=>group.length>1&&titled(group)?group:[]);
  if(!inner.every(group=>!titled(group)||running(group))||!listed.some(group=>fits(group.length)))return [];
  if(outer.length===1)return plain(listed[0]);
  const entries=outer.flatMap((line,index)=>[[line,0],...listed[index].map(child=>[child,1])]);
  return fits(entries.length)?entries:[];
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
  const contents=el('details');
  contents.open=globalThis.innerWidth>600;
  contents.append(el('summary',`이 기준의 항목 ${items.length}개`),list);
  nav.append(contents);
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
  for(const {text,end,kind,rank,indent,marker,heading,anchor} of lines){
    if(kind==='gap'){body.append(el('span',text+end,'notice-paragraph-gap'));continue}
    const node=el('span',undefined,`notice-line notice-${kind}${heading?' notice-heading':''}`);
    if(indent)node.setAttribute('style','--in:'+Math.min(indent,16));
    if(heading){node.setAttribute('role','heading');node.setAttribute('aria-level',Math.min(4+Math.floor(rank/2),6))}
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
