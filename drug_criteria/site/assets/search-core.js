// Pure search logic, shared by the page and tests/search-core.test.js. Must not touch the DOM.
const SearchCore=(()=>{
const MFDS_DETAIL_URL='https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=';
const dateLabel=date=>date?`${date.slice(0,4)}-${date.slice(4,6)}-${date.slice(6)}`:'';
const criterionNoticeHeading=record=>record.series&&!record.notice_number?'':`${record.notice_label||'고시'} 제${record.notice_number}호`;
const byNewest=(a,b)=>b.effective_date.localeCompare(a.effective_date)||b.sequence.localeCompare(a.sequence);
const baseName=name=>name.replace(/[(].*$/,'');
const brandName=name=>baseName(name).replace(/[0-9][0-9./]*(밀리그램|밀리그람|그램|그람|밀리리터|리터|마이크로그램|mg|㎎|㎍|ml|㎖|g|iu|%|만단위|단위).*$/i,'').trim().toLowerCase();
const normalizeSearchText=text=>text.normalize('NFKC').replace(/[‐‑‒–—−]/g,'-').toLowerCase().replace(/\s+/g,' ').trim();
const compactName=text=>String(text).normalize('NFKC').toLowerCase().replace(/\s+/g,'');
const documentAlphabet='0123456789abcdefghijklmnopqrstuvwxyz';
function documentMayMatch(grams,phrase){
  if(!grams||grams.length!==5832||!/^[a-z0-9]{3,}$/.test(phrase))return true;
  for(let i=2;i<phrase.length;i++){
    const offset=(documentAlphabet.indexOf(phrase[i-2])*36+documentAlphabet.indexOf(phrase[i-1]))*36+
      documentAlphabet.indexOf(phrase[i]);
    if(!(grams.charCodeAt(offset>>3)&1<<(offset&7)))return false;
  }
  return true;
}
const koreanPhrase=text=>/^[가-힣 ]+$/.test(text);
// CT must not match injeCTion: two to four Latin letters count at the start of a word, or closing one as in eGFR or uACR.
const latinStarts=new Map();
// 귀 질환 typed apart is not in 희귀질환: a lone syllable typed as the first word has to start one, or to follow an
// adjective as in 울혈성심부전. 암 ends the name of a cancer, so 암 검사 is in 자궁경부암검사.
const opensApart=phrase=>/^[가-힣] /.test(phrase),startsAlone=phrase=>opensApart(phrase)&&phrase[0]!=='암';
// 비소세포폐암 is the opposite of 소세포폐암, and 비호지킨림프종 of 호지킨림프종. The 비 of 마비환자 ends a word,
// and the one of 비중격 is the nose.
const ofTheNose=/^(?:중격|강|부비동|점막|인두|갑개|출혈(?!성)|폐색|충혈|용종|용적|성형|변형|골절|분비물|캐뉼라|내시경)/;
const isOpposite=(text,at)=>/(?:(?:(?<![가-힣])|(?<=성))비 ?|(?<![a-z])non[- ]?)$/.test(text.slice(Math.max(at-5,0),at))&&!ofTheNose.test(text.slice(at,at+4));
// 자71 is not in 자714: the number of a code ends where the phrase ends.
const runsOn=(text,end,phrase)=>/[가-힣][0-9]+$/.test(phrase)&&/[0-9]/.test(text[end]??'');
function textAt(text,term){
  const alone=startsAlone(term);
  let at=text.indexOf(term);
  while(at>=0&&(runsOn(text,at+term.length,term)||at>0&&(isOpposite(text,at)||alone&&text[at-1]!=='성'&&/[가-힣]/.test(text[at-1]))))
    at=text.indexOf(term,at+1);
  if(at<0||!/^[a-z]{2,4}$/.test(term))return at;
  if(!latinStarts.has(term))latinStarts.set(term,new RegExp(`(?<![a-zà-öø-ɏ])(?:${term}|[emu]${term}(?![a-zà-öø-ɏ]))`));
  const hit=text.match(latinStarts.get(term));
  return hit?hit.index+hit[0].length-term.length:-1;
}
const textIn=(text,term)=>textAt(text,term)>=0;
// 중환자 is not in 6항목 중 환자, nor 손등 in 손 등: there 중 and 등 are words of the sentence.
function joinsOthers(parts,before,phrase){
  const typed=phrase.split(' ');
  if(startsAlone(phrase)&&before!=='성'&&/[가-힣]/.test(before))return true;
  return parts.length>1&&(/^[중시후이등]$/.test(parts[0])&&typed[0]!==parts[0]||parts.at(-1)==='등'&&typed.at(-1)!=='등');
}
// Korean spacing varies, but 게실 must not match 환자에게 실시: a lone syllable that opens the match
// has to start a word, and when the match is all lone syllables the last one has to end one.
function spacedIn(text,phrase,compact=compactName(text)){
  const typed=phrase;
  phrase=compactName(phrase);
  if(!compact.includes(phrase))return false;
  text=text.normalize('NFKC').toLowerCase();
  const pattern=Array.from(phrase,char=>char.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('\\s*');
  for(const match of text.matchAll(new RegExp(pattern,'g'))){
    const parts=match[0].split(/\s+/),end=match.index+match[0].length;
    if(isOpposite(text,match.index)||runsOn(text,end,phrase)||joinsOthers(parts,text[match.index-1]??'',typed))continue;
    if(parts.length<2||(parts[0].length>1||!/[가-힣]/.test(text[match.index-1]??''))&&
      (parts.some(part=>part.length>1)||!/[가-힣]/.test(text[end]??'')))return true;
  }
  return false;
}
// Spaces beside Korean vary: 비타민 D is also written 비타민D.
const squeezed=phrase=>phrase.replace(/(?<=[가-힣]) | (?=[가-힣])/g,'');
// Where the phrase stands in a normalized text, whatever the spaces beside its Korean: 만성 폐쇄성 폐질환 is in 만성폐쇄성폐질환.
// Where spaces split the match, a lone character at either end has to be a whole word: 에도반 is not in 에도 반드시.
// A letter or digit that opens the phrase has to start a word: 2형 당뇨병 is not in 제12형당뇨병.
let prosePattern=null,proseOf='';
// Notices write 다발성 경화증 and 다발경화증, 강직성 척추염 and 강직척추염.
const plainName=name=>squeezed(name).replace(/(?<=[가-힣]{2})성(?=[가-힣]{2})/g,'');
// Official names of one disease that differ in more than that.
const SAME_NAMES=[['만성신질환','만성신장질환','만성신장병','만성콩팥병'],['골수형성이상증후군','골수이형성증후군'],
  ['이식편대숙주질환','이식편대숙주병'],['선천성심장질환','선천성심장병']];
// The plain name typed, then the other official names of the same disease.
function spellings(phrase){
  const typed=squeezed(phrase);
  const others=SAME_NAMES.flatMap(names=>names.filter(name=>typed.includes(name))
    .flatMap(name=>names.filter(other=>other!==name).map(other=>typed.replaceAll(name,other))));
  return [...new Set([typed,...others].map(plainName))];
}
// The pattern of a name: spaces beside Korean vary, and 성 may stand between two letters on either side.
const spacedName=name=>Array.from(name,(char,at)=>(!at?'':/^[가-힣]{4}$/.test(name.slice(Math.max(at-2,0),at+2))?'성? ?':
  /[가-힣]/.test(name.slice(at-1,at+1))?' ?':'')+char.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('');
function *proseSpots(text,phrase){
  if(proseOf!==phrase){
    proseOf=phrase;
    prosePattern=new RegExp(spellings(phrase).map(spacedName).join('|'),'g');
  }
  for(const match of text.matchAll(prosePattern)){
    const parts=match[0].split(' '),end=match.index+match[0].length,before=text[match.index-1]??'';
    if(/^[0-9a-z]/.test(match[0])&&/[0-9a-z]/.test(before)||isOpposite(text,match.index)||runsOn(text,end,phrase)||joinsOthers(parts,before,phrase))continue;
    // Another spelling has to start a word: 안정성 협심증 is not 불안정 협심증.
    if(/[가-힣]/.test(before)&&squeezed(match[0])!==squeezed(phrase))continue;
    if(parts.length<2||(parts[0].length>1||!/[가-힣]/.test(before))&&
      (parts.at(-1).length>1||!/[가-힣]/.test(text[end]??'')))yield [match.index,end];
  }
}
function proseAt(text,phrase){
  const at=textAt(text,phrase);
  if(at>=0)return [at,at+phrase.length];
  return phrase.length<=512&&/[가-힣]/.test(phrase)?proseSpots(text,phrase).next().value??null:null;
}
const proseIn=(text,phrase)=>proseAt(text,phrase)!==null;
// Everyday words, whole words only: 간질약 is a drug for epilepsy, but 간질성 폐질환 is a lung disease.
// Abbreviations in either case, but not inside FDG-PET, CAD/CAM or tenofovir AF, nor in MS Contin or PE tube, which name another thing.
// PET-CT is also written PET/CT and PET CT.
// The same rule is in contracts/everyday_names.py.
let everydayPattern=null,everydayOf=null,everydayOfficial=null,everydayAsked='';
const everydayKey=word=>word.replace(/[ /-]/g,'').toUpperCase();
// The pattern holds only the words that the phrase can contain: one of the whole table takes long to prepare.
function everydayRule(names,phrase=''){
  if(everydayOf!==names){
    everydayOf=names;
    everydayAsked=null;
    everydayOfficial=new Map(Object.entries(names).map(([word,official])=>[everydayKey(word),official]));
  }
  const typed=everydayKey(phrase);
  if(everydayAsked!==typed){
    everydayAsked=typed;
    const words=Object.keys(names).filter(name=>typed.includes(everydayKey(name))).sort((a,b)=>b.length-a.length||(a<b?-1:1)).map(name=>/^[0-9A-Z-]+$/.test(name)?`(?<![0-9a-z/+-])(?<!tenofovir )${name.replace('-','[ /-]?')}(?![0-9a-z/+-]| cam| contin| tube)`:Array.from(name).join(' ?'));
    everydayPattern=words.length?new RegExp(`(?<![가-힣])(${words.join('|')})(?: ?(?:치료비|치료|환자|(약|치료약|치료제|주사|검사|촬영|수술|시술|이식|발치|요법|입원료)))?(?![가-힣])`,'gi'):null;
  }
  return everydayPattern;
}
const everydayNames=(names,phrase)=>{const rule=everydayRule(names,phrase);return rule?[...phrase.matchAll(rule)].map(match=>[match[1].toUpperCase(),everydayOfficial.get(everydayKey(match[1]))]):[]};
function officialPhrase(names,phrase){
  const rule=everydayRule(names,phrase),typed=everydayKey(phrase);
  if(!rule)return phrase;
  // 유전성 혈관부종(HAE) says the same thing twice, and the title 난포자극호르몬 (FSH) 주사제 is written so.
  // 백혈병(AML) means the leukemia the abbreviation names, while B형간염 (HBV) means the disease and not only its virus.
  const [,before='',short='']=phrase.match(/^(.*[가-힣]) ?\(([0-9a-z/ -]+)\)$/i)||[],full=everydayOfficial.get(everydayKey(short))??'',same=everydayKey(full);
  const named=everydayKey(before);
  if(same&&same.endsWith(named)&&same!==named)return full.toLowerCase();
  if(same&&(named.includes(same)||same.startsWith(named)||named.length>1&&same.includes(named)))return before;
  return phrase.replace(rule,(match,word,ending='')=>{
    // A search phrase is in lower case: HBV is b형간염 바이러스.
    const name=everydayOfficial.get(everydayKey(word)).toLowerCase();
    if(/^[ -~]+$/.test(word)&&typed.includes(everydayKey(name)))return match;
    // ITI 요법 is 면역관용요법, and PCI 시술 is 관상동맥중재술.
    return name.endsWith(ending)||['수술','시술'].includes(ending)&&name.endsWith('술')?name:name+' '+ending;
  });
}
const phraseIn=(field,phrase)=>proseIn(field,phrase)||(koreanPhrase(phrase)&&spacedIn(field,phrase));
// 고혈압약 starts a word in "고혈압약제", not in "폐동맥고혈압 약제".
const startsWord=(field,phrase,end='')=>new RegExp('(?:(?<![가-힣a-z])|(?<=[0-9][가-힣]))'+Array.from(compactName(phrase),
  char=>char.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('\\s*')+end).test(field.normalize('NFKC').toLowerCase());
// 의치 stands only in the middle of a word in 모의치료.
const insideWord=(field,phrase)=>{
  const word=compactName(phrase).replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),text=field.normalize('NFKC').toLowerCase();
  return Array.from(compactName(phrase)).length===2&&new RegExp(`[가-힣]${word}[가-힣]`).test(text)&&!new RegExp(`(?<![가-힣])${word}|${word}(?![가-힣])`).test(text);
};
// The cancer a regimen is filed under.
function filedCancer(record){
  const path=record.series==='hira_onc'?(record.class_header||'').split(' › '):[];
  return path.length>2&&path[1]==='주요 암종별 항암요법'?path[2].replace(/^[\d-]+\.\s*/,'').split('(')[0].trim():'';
}
// 폐암 names the chapters 비소세포폐암 and 소세포폐암, and 소세포폐암 only the second.
function namesCancer(record,phrase){
  const asked=plainName(compactName(phrase));
  return asked.length>1&&filedCancer(record).split('/').some(name=>{
    name=plainName(compactName(name));
    return name.endsWith(asked)&&!name.endsWith('비'+asked);
  });
}
// A regimen for 비소세포폐암 is not similar to "소세포폐암 키트루다", nor the other way round.
function filesOpposite(record,phrase){
  const asked=compactName(phrase);
  return filedCancer(record).split('/').map(compactName).some(name=>
    name[0]==='비'&&textIn(asked,name.slice(1))&&!asked.includes(name)||name&&asked.includes('비'+name)&&!textIn(asked,name));
}
const noticeCode=/^(?:(?:고시|공고)\s*)?제?\s*((?:19|20)[0-9]{2}-[0-9]{1,4})\s*호?$/;
const codeShape=/^(?:[0-9]{9}|[A-Z][0-9]{8}|[0-9]{8}[A-Z]|[0-9]{4}[0-9A-Z]{2}[A-Z]{3}|[A-Z][0-9]{4,5}|[가나다라마바사아자차카타파하거너더러머버서어저처고노도로모보소오조초][0-9]{2,4}(?:[가-힣][0-9]{1,2}|-[0-9]{1,3})?|[A-Z][0-9]{2}(?:\.[0-9]{1,3})?|[A-Z][0-9]{7}|[0-9]{6})$/;
const latinFeeCode=/^[A-Z]{2}[0-9]{3,4}$/;
const koreanProcedure=/^([가나다라마바사아자차카타파하거너더러머버서어저처고노도로모보소오조초])[ \t]*(?:-[ \t]*)?(\d{2,4}(?:[가-힣]\d{1,2}|-\d{1,3})?)$/;
function codeKey(phrase){
  const text=phrase.normalize('NFKC').replace(/[‐‑‒–—−]/g,'-').trim();
  const procedure=text.match(koreanProcedure);
  if(procedure)return procedure[1]+procedure[2];
  const upper=text.toUpperCase();
  return text.match(noticeCode)?.[1]||((codeShape.test(upper)||latinFeeCode.test(upper))?text.toLowerCase():'');
}
const queryDate=/(?<!\S)(?:([12][0-9]{3})([-/.])([0-9]{2})\2([0-9]{2})|([12][0-9]{7})|([12][0-9]{3})년 +([0-9]{1,2})월 +([0-9]{1,2})일)(?!\S)/g;
const queryCancer=/(?<!\S)((?:비?소세포폐|폐|유방|위|대장|직결장|간|췌장|담도|식도|신장|요로상피|갑상선|자궁)암|n?sclc)(?!\S)/iu;
const cancerShort={nsclc:'비소세포폐암',sclc:'소세포폐암'};
// 유방 암 is the one word 유방암, and 비소세포 폐암 is 비소세포폐암, but 양성자 암 치료 is two words.
const cancerApart=/(?<![가-힣])(유방|비?소세포폐|폐|간|간세포|위|식도|대장|직장|결장|직결장|소장|항문|담도|담낭|췌장|두경부|구강|인두|후두|갑상선|자궁|자궁경부|자궁내막|난소|난관|복막|전립선|고환|방광|신장|신우|요관|요로상피|피부|혈액|골|설|부신|음경|중추신경계|메르켈세포|일차복막|고형) (?=암(?![가-힣]))|(?<=소세포)(?: |성 ?)(?=폐 ?암(?![가-힣]))/g;
// HIRA files 대장암, cancer of the colon and the rectum, under "직결장암(Colon and Rectal Cancer)".
const cancerChapters={대장암:'직결장암'};
// The chapter a drug for these cancers is filed in. The chapter is wider, so the name alone is not replaced.
const cancerFiled={...cancerChapters,방광암:'요로상피암',자궁내막암:'자궁암',뇌종양:'중추신경계암',신경내분비종양:'신경내분비 신생물'};
const queryLine=/(?<!\S)([1-9]차(?: 이상)?)(?!\S)/u;
const lineTreatment=/(?<!\S)([1-9]차(?: 이상)?) ?(?:치료(?:제|약)?|항암(?:제|약|요법)|약제?)(?!\S)/gu;
const queryWart=/(?<!\S)사마귀\s*제거(?:술)?(?!\S)/u;
const assignmentCode=/^[가-힣][0-9]{1,4}(?:-[0-9]+)?(?:[가-힣0-9-]|\([가-힣0-9]+\))*$/u;
const feeCode=/^(?=[a-z0-9]*\d)[a-z0-9]{5}(?:[a-z0-9]{3,4})?$/;
const queryCode=value=>codeKey(value)||((assignmentCode.test(value)||feeCode.test(value)||value==='v193')?value:'');
function removeQueryFilters(query,keys){
  query=query.replace(cancerApart,(match,organ='')=>organ);
  if(keys.includes('cancer'))query=query.replace(queryCancer,' ');
  if(keys.includes('line'))query=query.replace(queryLine,' ');
  return query.trim().replace(/\s+/g,' ');
}
// Every record here is a 급여기준, so "키트루다 급여기준" asks for 키트루다.
// What a reader asks about a criterion, and no criterion is named by: 임플란트 가격, 성장호르몬 보험 되나요.
const question=/(?<=\S)(?<!요양급여)(?<!국민)(?: (?:(?:건강)?보험 ?)?(?:적용|처리|급여)? ?(?:되나요?|될까요?|되는지|가능한가요|가격|비용|얼마(?:인가요|예요)?)| (?:건강)?보험(?: ?(?:적용|처리))?| (?:[0-9]+ ?(?:년|달|개월|주|일)에 )?몇 ?(?:개|번|회|년|살|세|개월|일|주|차)(?: ?(?:까지|마다|부터|동안|이상|이내|에))?(?: ?(?:한 ?번|가능))?| (?:언제|어디)(?: ?(?:까지|부터))?)+$/;
// A cancer and the word typed against it are two words: 폐암키트루다, 유방암유전자검사.
const cancerJoined=/(?<![가-힣])((?:비?소세포폐|폐|유방|위|대장|직결장|간|췌장|담도|식도|신장|요로상피|갑상선|자궁|자궁경부|자궁내막|난소|전립선|방광|두경부|신)암)(?!종|성|세포)(?=[가-힣]{2})/g;
// 자71가3, 자71가 3 and 자-71-가-(3) are 자71가(3). 자658주1 is the first note of 자658.
const codeForm=text=>text.replace(/^([가-힣]) ?-?([0-9]{1,4}(?:-[0-9]+)?) ?-?([가나다라마바사아자차카타파하]) ?-?\(?([0-9]{1,2})\)?$/,'$1$2$3($4)');
const askedName=text=>text.replace(question,'').replace(/^(?!(?:비?급여|선별급여|(?:건강)?보험|요양급여|인정|기준) )(\S*[a-z가-힣]\S*) (?:(?:건강)?보험 ?)?(?:(?:요양)?급여 ?(?:인정 ?)?기준|급여|(?:인정 ?)?기준)$/i,'$1');
function parseQuery(text,day='',validDate=()=>false){
  let query=normalizeSearchText(text);
  query=query.replace(/[?!\s]+$/,'')||query;
  const dates=query.length<=512?[...query.matchAll(queryDate)]:[];
  let inline=false;
  if(dates.length===1){
    const match=dates[0];
    const candidate=match[5]||(match[1]?match[1]+match[3]+match[4]:
      match[6]+match[7].padStart(2,'0')+match[8].padStart(2,'0'));
    const remainder=normalizeSearchText(query.slice(0,match.index)+' '+query.slice(match.index+match[0].length));
    if(remainder&&validDate(candidate)){
      day=candidate;
      query=remainder;
      inline=true;
    }
  }
  query=askedName(codeForm(query).replace(cancerApart,(match,organ='')=>organ).replace(cancerJoined,'$1 '));
  const cancer=query.length<=512&&query.match(queryCancer),line=cancer&&query.match(queryLine);
  const name=cancer&&(cancerShort[cancer[1]]||cancer[1]),filters=line?{cancer:cancerChapters[name]||name,line:line[1]}:{};
  const literal=line?askedName(normalizeSearchText(query.replace(lineTreatment,'$1').replace(queryCancer,' ').replace(queryLine,' '))):query;
  const routeText=/[0-9]/.test(query)?query.replace(dosePattern,match=>doseSignature.test(match)?' ':match).replace(queryDate,' '):query;
  const whole=routeText===query?queryCode(query):'',codes=whole?[whole]:[...new Set(routeText.split(' ').map(queryCode).filter(Boolean))];
  const routes=query.length<=512&&queryWart.test(query)?['사마귀제거술']:[];
  return {query,literal,codes:query.length>512||codes.length>8?[]:codes,routes,day,inline,filters};
}
const productFormEnd=/(?:장용코팅정|필름코팅정|구강붕해정|서방정|서방캡슐|연질캡슐|프리필드주|주사액|주사제|캡슐|시럽|과립|점안액|흡입액|주|정)$/;
const permitFormEnd=/(?:장용코팅정|필름코팅정|구강붕해정|서방정|서방캡슐|연질캡슐|프리필드주|주사액|주사제|캡슐|시럽|과립|점안액|흡입액|현탁액|내복액|점비액|경질캡슐|흡입제|주사|크림|연고|겔|패취|패치|좌약|산|액|주|정)$/;
const doseNumber='[0-9]+(?:\\.[0-9]+)?';
const doseWord='마이크로그램|밀리그램|밀리그람|그램|그람|mcg|μg|ug|mg|g|단위|iu|%';
const volumeWord='밀리리터|리터|ml|l';
const doseAtom=doseNumber+'(?:\\s*(?:'+doseWord+'))?';
const dosePattern=new RegExp('(?<![\\d./])'+doseAtom+'(?:\\s*/\\s*'+doseAtom+')*(?:\\s*/\\s*(?:'+doseNumber+'\\s*)?(?:'+volumeWord+'))?(?![a-z가-힣\\d.]|\\s*/)','g');
const doseSignature=new RegExp(doseNumber+'\\s*(?:'+doseWord+')(?![a-z가-힣])');
const doseAmount=new RegExp('^('+doseNumber+')\\s*('+doseWord+')?$');
const doseVolume=new RegExp('^('+doseNumber+')?\\s*('+volumeWord+')$');
const doseUnits={마이크로그램:['mg',.001],mcg:['mg',.001],μg:['mg',.001],ug:['mg',.001],밀리그램:['mg',1],밀리그람:['mg',1],
  그램:['mg',1000],그람:['mg',1000],g:['mg',1000],단위:['iu',1]};
function doseKey(expression,unitless=false){
  const parts=expression.split(/\s*\/\s*/);
  const volume=parts.length>1&&parts.at(-1).match(doseVolume);
  if(volume)parts.pop();
  const amounts=parts.map(part=>part.match(doseAmount));
  if(!amounts.every(Boolean))return '';
  const unit=amounts.at(-1)[2];
  if(!unit&&(volume||amounts.some(amount=>amount[2])))return '';
  const values=amounts.map(([,value,kind])=>{
    kind=kind||unit||'';
    const [normalized,factor]=doseUnits[kind]||[kind,1];
    return [normalized,Math.round(Number(value)*factor*1e9)/1e9];
  });
  const kind=values[0][0];
  if(unitless)return !volume&&values.every(([other])=>other===kind)?':'+amounts.map(amount=>Number(amount[1])).join('/'):'';
  let key=values.every(([other])=>other===kind)?kind+':'+values.map(([,value])=>value).join('/'):
    values.map(([other,value])=>other+':'+value).join('/');
  if(volume)key+='/ml:'+Number(volume[1]||1)*(['l','리터'].includes(volume[2])?1000:1);
  return key;
}
function productQuery(phrase){
  const text=phrase.normalize('NFKC').toLowerCase().trim();
  if(/[0-9]$/.test(text)||doseSignature.test(text))for(const match of text.matchAll(dosePattern)){
    const prefix=text.slice(0,match.index).trimEnd();
    if(match.index+match[0].length!==text.length||prefix.endsWith('/')||!/[a-z가-힣]/.test(prefix))continue;
    const dose=doseKey(match[0]);
    if(dose&&(!dose.startsWith(':')||dose.includes('/')))return [compactName(prefix),dose];
  }
  return [compactName(text),''];
}
function permitLabel(name,unitless=false){
  const [title,pack='']=name.normalize('NFKC').toLowerCase().split('_(',2);
  const label=title.split('(',1)[0].trim(),titleDose=doseSignature.test(label);
  const text=titleDose?label:pack.replace(/\/\s*1\s*(?:정|캡슐|포|병|앰플|바이알)\s*\)?$/,'');
  for(const match of text.matchAll(dosePattern)){
    const prefix=text.slice(0,match.index).trimEnd();
    if(!doseSignature.test(match[0])||prefix.endsWith('/'))continue;
    const stem=compactName(titleDose?prefix:label),tail=text.slice(match.index+match[0].length).trimStart();
    if(prefix.endsWith(',')||/^[;·]/.test(tail))return [stem,''];
    if(!tail.includes(','))return [stem,doseKey(match[0],unitless)];
    const amounts=text.slice(match.index).split(',').map(part=>part.trim());
    const doses=amounts.map(part=>doseSignature.test(part)?doseKey(part,unitless):'');
    return [stem,doses.every(Boolean)?[...new Set(doses)].join(','):''];
  }
  return [compactName(label),''];
}
const permitDose=(name,unitless=false)=>permitLabel(name,unitless)[1];
function productDoseMatches(name,wanted){
  return !!wanted&&permitDose(name,wanted.startsWith(':')).split(',').includes(wanted);
}
function incompleteCombinationDose(dose,wanted){
  const prefix=wanted+'/';
  return !!wanted&&dose.split(',').some(amount=>amount.startsWith(prefix)&&!amount.slice(prefix.length).startsWith('ml:'));
}
function productNameMatches(name,requested){
  const [product]=permitLabel(name),form=productForm(requested);
  return product.replace(permitFormEnd,'')===requested.replace(permitFormEnd,'')&&(!form||productForm(product)===form);
}
function productQueryKey(phrase,names){
  const [key]=productQuery(phrase),base=key.replace(productFormEnd,'');
  return own(names,key)&&own(names,base)&&names[base]===names[key]?base:key;
}
function queryShape(phrase,names={},productCodes=new Set(),citations={}){
  const code=codeKey(phrase);
  if(code&&(productCodes.has(code)||own(citations,code)))return 'code';
  return own(names,productQuery(phrase)[0])?'product':'general';
}
// The ingredient a price or ingredient code stands for: 680900180 is edoxaban. Its criteria are what the code asks for.
function codedNames(index){
  const found=new Map();
  for(const row of index?.rows||[])for(const code of [row[0],row[3]]){
    const key=code.toLowerCase();
    found.set(key,(found.get(key)||new Set()).add(row[9]));
  }
  return Object.fromEntries([...found].filter(([,names])=>names.size===1&&[...names][0]).map(([code,names])=>[code,[...names][0]]));
}
const nameKey=text=>normalizeSearchText(text).replace(/[- ]+/g,' ').trim();
function procedureName(phrase,lookup){
  return lookup?.procedureMap?.get(nameKey(phrase))??null;
}
// "유방암 항암제" asks for the drugs filed under 유방암.
// No official list sets the targeted or immune drugs for a cancer apart.
const cancerDrugs=/^(\S+(?:암|종|종양)|\S*백혈병) ?(?:((?:표적|면역) ?(?:치료제|치료|항암제))|항암 ?(?:제|약|주사|치료|요법)|항암|치료제|치료약|치료|약)$/;
// The words of "폐암 키트루다" that may each name a drug: notices file a regimen under the cancer by its ingredient.
const askedWords=(names,phrase)=>officialPhrase(names,phrase).split(/\s+/).filter(word=>word&&!ASKING.has(word));
const cancerName=/(?:암|종양|백혈병|림프종|골수종|흑색종|육종|세포종|중피종|기스트)$/;
function besideCancer(names,phrase){
  const words=askedWords(names,phrase),others=words.filter(word=>!cancerName.test(word));
  return others.length<words.length?others.filter(word=>Array.from(word).length>1).slice(0,3):[];
}
// 폐암 키트루다 is searched as 폐암 pembrolizumab.
const withIngredients=(names,phrase,drugs)=>askedWords(names,phrase).map(word=>drugs.get(word)??word).join(' ');
const cancerPart=(names,phrase)=>{const match=officialPhrase(names,phrase).match(cancerDrugs);return match?.[2]?[match[1],match[2]]:[]};
const chapterNames=phrase=>Object.entries(cancerChapters).filter(([word])=>word===(phrase.match(cancerDrugs)?.[1]??phrase));
// Read "무릎인공관절" as "무릎 인공관절": the fewest words that criteria or everyday names write, the longest first.
// Matching ignores spaces, so nothing the joined word finds is lost. A word with an unknown part, or a part of one
// syllable, stays as it is. The same rule is in search/query_shape.py.
let knownFor=null,knownOthers=null;
function wordsApart(lookup,phrase,everyday){
  const {classes,forms}=lookup.scoring;
  if(knownFor!==lookup){
    everydayRule(everyday);
    knownFor=lookup;
    knownOthers=new Set([...lookup.generic,...classes.ignored,...classes.words,...Object.values(forms).flatMap(form=>form.query),...everydayOfficial.keys()]);
  }
  const known=word=>own(lookup.terms,word)||own(lookup.title_terms,word)||knownOthers.has(word)||
    classes.ignored.some(end=>word.endsWith(end)&&own(lookup.terms,word.slice(0,-end.length)));
  const better=(a,b)=>!b||compareKeys([a.length,...a.map(part=>-part.length)],[b.length,...b.map(part=>-part.length)])<0;
  return phrase.split(' ').flatMap(word=>{
    if(!/^[가-힣]{4,}$/.test(word)||known(word))return [word];
    const best=[[]];
    for(let end=1;end<=word.length;end++)for(let start=0;start<end-1;start++){
      if(!best[start]||!known(word.slice(start,end)))continue;
      const split=[...best[start],word.slice(start,end)];
      if(better(split,best[end]))best[end]=split;
    }
    const split=best[word.length];
    return split&&split.length<5?split:[word];
  }).join(' ');
}
function criteriaPhrase(phrase,aliases,lookup,everyday={}){
  let [key]=productQuery(phrase);
  if(own(aliases,key)&&aliases[key])return aliases[key];
  if(lookup)phrase=askedName(wordsApart(lookup,phrase,everyday));
  phrase=officialPhrase(everyday,phrase);
  phrase=phrase.match(cancerDrugs)?.[1]??phrase;
  if(own(cancerChapters,phrase))phrase=cancerChapters[phrase];
  [key]=productQuery(phrase);
  const pair=procedureName(phrase,lookup);
  if(pair){
    phrase=wordsApart(lookup,normalizeSearchText(pair[1]),everyday);
    [key]=productQuery(phrase);
  }
  if(lookup&&koreanPhrase(phrase)&&!opensApart(phrase)&&(own(lookup.terms,key)||own(lookup.title_terms,key)))return key;
  return phrase;
}
// 와파린 is searched as warfarin and Cystostomy as 방광루설치술, but a criterion that writes 와파린 or Cystostomy holds what was typed.
// So does one that writes 무릎, which is searched as 슬관절. An abbreviation is read as its Korean term, and some criteria print only the abbreviation.
function typedName(phrase,aliases,lookup,everyday={},written=[]){
  const [key]=productQuery(phrase);
  if(own(aliases,key)&&aliases[key])return key.length>1&&aliases[key]!==key?key:'';
  if(procedureName(phrase,lookup))return nameKey(phrase);
  return everydayNames(everyday,phrase).some(([word])=>/^[ -~]+$/.test(word)||written.includes(word.replaceAll(' ','')))?phrase:'';
}
// RA is not in "radiation".
// 틀니 is also in 완전틀니, but the drug 로사 is not in 칼로사.
const writesName=({searchFields:[title,body,,,,,aliases]},typed,written=[])=>written.some(word=>word&&typed.replaceAll(' ','').includes(word))
  ?phraseIn(title,typed)||phraseIn(aliases||'',typed)||proseIn(body,typed)
  :Boolean(typed)&&[title,body,aliases].some(field=>startsWord(field,typed,/[0-9a-z]$/.test(typed)?'(?![0-9a-z])':''));
function brandQuery(index,phrase){
  if(!index)return null;
  const key=productQueryKey(phrase,index.aliases);
  const codes=new Set(own(index.names,key)?index.names[key]:[]);
  // The file of names says it before the products have arrived.
  if(index.known&&codes.size)return [/[가-힣]/.test(key)?key.replace(productFormEnd,''):index.known[0]||key,new Set(index.known[1])];
  const rows=index.rows.filter(row=>codes.has(row[0]));
  if(!rows.length)return null;
  const current=rows.filter(row=>row[4]!=='삭제');
  const shown=current.length?current:rows,classes=new Set(shown.map(row=>row[11]).filter(Boolean));
  if(/[가-힣]/.test(key))return [key.replace(productFormEnd,''),classes];
  // Criteria name the Korean product, so an English name goes by the shortest one it stands for.
  const names=shown.map(row=>productQuery(row[1].split(/[_(]/)[0])[0].replace(productFormEnd,'')).filter(Boolean);
  return [names.sort((a,b)=>a.length-b.length||(a<b?-1:a>b?1:0))[0]||key,classes];
}
function titleNamesBrand(title,brand){
  const clauses=title.matchAll(/\(\s*품명\s*[:∶]?\s*([^)]*)\)/g);
  for(const clause of clauses)for(const name of clause[1].split(/[,，;]|\s+(?:및|등)(?![가-힣])/)){
    if(name.trim()&&productQuery(name)[0].replace(productFormEnd,'')===brand)return true;
  }
  return false;
}
function criterionMatchesBrand(record,[brand,classes]){
  return classes.has(record.series==='hira_onc'?'421':record.class_no)||titleNamesBrand(record.title,brand);
}
const productsFirst=(shape,exactCriterion)=>shape==='product'||(shape==='code'&&!exactCriterion);
// Two Korean spellings of one drug name: 하이드로/히드로, -마이드/-미드, -니움/-늄, -버/-비르, 이마티닙/이매티닙, 설트랄린/서트랄린.
// 일산화 and 이산화 stay apart.
const sounds=[['^레베','레비'],['친$','틴'],['드로네이트$','드론산'],['(?:버|비어)$','비르'],['ᅵ움','ᅲᆷ'],['ᅡ이(?!ᆫ)','ᅵ'],
  ['ᅦ이(?![ᆨ-ᇂ])','ᅦ'],['[ᅢᅦ]','ᅡ'],['ᅲ','ᅮ'],['르(?=[^ᄅᆨ-ᇂ])|(?<!이)ᆯ(?=[ᄀ-ᄄᄆ-ᄊᄌ-ᄒ])',''],['ᆨ(?=ᄉ)',''],['[ᄌᄊ]','ᄉ']
].map(([pattern,sound])=>[new RegExp(pattern.normalize('NFD'),'g'),sound.normalize('NFD')]);
const soundKey=name=>/^[가-힣]{3,}$/.test(name)?
  sounds.reduce((text,[pattern,sound])=>text.replace(pattern,sound),name.normalize('NFD')).normalize('NFC'):'';
function hiraProductRoute(phrase){
  const code=codeKey(phrase);
  if(code)return /^[a-z0-9]{9}$/.test(code)?`codes/${code.slice(0,3)}`:'';
  return hiraNameRoute(productQuery(phrase)[0]);
}
function hiraNameRoute(key){
  if(!key)return '';
  // Two Korean syllables spread names well enough; Latin names need four letters.
  const latin=/^[a-z]/.test(key),chars=latin?Array.from(key).slice(0,4):[...Array.from(key),'\0'].slice(0,2);
  return `names/${chars.reduce((bucket,char)=>(bucket*65599+char.codePointAt(0))%(latin?128:512),0)+(latin?512:0)}`;
}
function hiraProductGroups(rows){
  const groups=new Map();
  for(const row of rows){
    const ingredient=row[10]||row[9]||row[3]||row[0];
    if(!groups.has(ingredient))groups.set(ingredient,[]);
    groups.get(ingredient).push(row);
  }
  return [...groups];
}
function checkedProducts(index){
  if(index?.version!==1||!Array.isArray(index.rows)||['aliases','names','links','criteria'].some(field=>!isPlainObject(index[field])))
    throw new Error('약가기준 품목 형식을 확인할 수 없습니다.');
  return index;
}
function hiraProductResults(index,phrase){
  if(!index)return [];
  const key=productQueryKey(phrase,index.aliases);
  const [requested,wanted]=productQuery(phrase);
  const shape=queryShape(phrase,index.aliases,new Set(index.rows.flatMap(row=>[row[0].toLowerCase(),row[3].toLowerCase()])));
  if(shape==='general')return [];
  const canonical=own(index.aliases,key)?index.aliases[key]:'',named=new Set(own(index.names,key)?index.names[key]:[]);
  const matches=index.rows.filter(row=>shape==='code'?[row[0].toLowerCase(),row[3].toLowerCase()].includes(codeKey(phrase)):
    named.has(row[0])||(canonical&&canonical===row[9]));
  const ranking=new Map(matches.map(row=>{
    const dose=productDoseMatches(row[1],wanted);
    const exact=dose&&named.has(row[0])&&productNameMatches(row[1],requested);
    return [row,[!exact,row[4]==='삭제',!named.has(row[0]),!dose,!compactName(row[1]).startsWith(key)]];
  }));
  return matches.sort((a,b)=>{
    const first=ranking.get(a),second=ranking.get(b);
    for(let field=0;field<first.length;field++){
      if(first[field]!==second[field])return Number(first[field])-Number(second[field]);
    }
    return a[0].localeCompare(b[0]);
  });
}
const classDisplayText=record=>typeof record.classDisplay==='string'?record.classDisplay:'';
const searchableCriterion=(record,base)=>{
  const classDisplay=classDisplayText(record);
  const member=record.coverageMember;
  const effective=member?.valid_from&&member.kind!=='snapshot'?member.valid_from:record.effective_date;
  const searchFields=base?.searchFields?[
    normalizeSearchText(record.title),base.searchFields[1],base.searchFields[2],dateLabel(effective),
    effective,base.searchFields[5],base.searchFields[6],base.searchFields[7],base.searchFields[8],base.searchFields[9],
    normalizeSearchText(classDisplay),
  ]:[
    record.title,record.body,record.class_header||'',dateLabel(effective),
    effective,criterionNoticeHeading(record),record.aliases||'',record.series_label||'',
    record.baseline_date||'',dateLabel(record.baseline_date),classDisplay,
  ].map(normalizeSearchText);
  const nameFields=[searchFields[0],searchFields[6]];
  return {...record,classDisplay,searchFields,nameFields,sortEffective:effective,compactNames:nameFields.map(compactName)};
};
const distinctClassHeader=record=>{const header=record.class_header.replace(/^\[[^\]]+\]\s*/,'').replace(/\s+/g,''),title=record.title.replace(/\s+/g,'');return header&&!header.startsWith(title)&&!title.startsWith(header)};
const TRUNCATED='\n\n[검색 색인에는 본문 일부만 표시됩니다. 전체 내용은 DB에서 확인하세요.]';
// Results drawn per '더 보기' page; common one-letter terms match hundreds of criteria and thousands of products.
const MFDS_GROUP_LIMIT=200,CRITERIA_LIMIT=50;
// Product search works on two-character fragments (build_site.write_mfds_shards). GRAM_BUCKETS must equal
// build_site.MFDS_GRAM_BUCKETS. Past FULL_INDEX_BLOCKS candidate blocks the full index is the cheaper download.
const GRAM_BUCKETS=256,FULL_INDEX_BLOCKS=80,MIN_PRODUCT_TERM=2;
function groupsBy(records,field){const groups=new Map();for(const record of records){if(!groups.has(record[field]))groups.set(record[field],[]);groups.get(record[field]).push(record)}return[...groups.values()]}
const PARAGRAPH_NUMBER=/[（(]?[0-9]{1,2}[.)．）] *|[①-⑳] */;
const SUBSECTION_NUMBER=/[가나다라마바사아자차카타파하][.)．）] */;
const SCOPE_HEADING=new RegExp(
  `^(?:${PARAGRAPH_NUMBER.source})?(?:약(?:효분류|제)의? +(?:적용 +)?범위|적용 +범위)`+
  '(?=$|[ :：.．○●◦•·–—-])[ :：.．]*'
);
const SCOPE_OPENING=/^(?:[○●◦•·–—-] *)*가[.)．）] *(?:항암요법제 사용 관련 *)?/;
const SCOPE_END=new RegExp(` +(?:(?:${PARAGRAPH_NUMBER.source})(?=[가-힣])|(?:${SUBSECTION_NUMBER.source}))`);
const SCOPE_STATEMENT=new RegExp(
  `^(?:${PARAGRAPH_NUMBER.source})?[^.!?:：]*?환자에게[,， ]*투여하는 +`+
  '([가-힣]+(?: [가-힣]+)*?제)(?:은|는)[ ,，:：]*허가사항 범위'
);
function withoutScopeParentheses(text){
  const parts=[];
  let depth=0,start=0;
  for(const token of text.matchAll(/[（(][0-9]{1,2}[)）]|[()（）]/g)){
    if(token[0]==='('||token[0]==='（'){
      if(depth===0)parts.push(text.slice(start,token.index),',');
      depth++;
    }else if((token[0]===')'||token[0]==='）')&&depth){
      depth--;
      start=token.index+token[0].length;
    }
  }
  if(depth===0)parts.push(text.slice(start));
  return parts.join('');
}
function scopeClassNames(text){
  const opening=text.replace(SCOPE_OPENING,'');
  const section=withoutScopeParentheses(opening).split(SCOPE_END,1)[0];
  const names=[];
  for(const segment of section.replace(/^[○●◦• ]+/,'').split(/[○●◦•]/)){
    const part=segment.trim();
    const entries=[...part.matchAll(/(?:^|[ ,，;；/、.．])\[?([0-9]{3})\]? *(?=[가-힣])/g)];
    if(!entries.length||entries[0].index!==0)break;
    for(const [index,entry] of entries.entries()){
      const start=entry.index+entry[0].length,end=entries[index+1]?.index??part.length;
      const name=part.slice(start,end).split(/[(（,，;；/、.．:：]/,1)[0].trim();
      if(name)names.push(name);
    }
  }
  return names;
}
const criterionRank=(record,terms)=>{
  const title=normalizeSearchText(record.title),aliases=normalizeSearchText(record.aliases||'');
  if(terms.some(term=>phraseIn(title,term)||phraseIn(aliases,term)))return 3;
  const className=normalizeSearchText(record.class_header||'').replace(/^\[\d+\] */,'');
  const classDisplay=normalizeSearchText(classDisplayText(record));
  if(terms.some(term=>textIn(className,term)||textIn(classDisplay,term)))return 2;
  if(className.startsWith('[일반원칙]')){
    const text=normalizeSearchText(record.body||'');
    const heading=text.match(SCOPE_HEADING);
    if(heading){
      const names=scopeClassNames(text.slice(heading[0].length));
      return names.some(name=>terms.some(term=>textIn(name,term)))?2:0;
    }
    const statement=text.match(SCOPE_STATEMENT);
    if(statement&&terms.some(term=>textIn(statement[1],term)))return 1;
  }
  return 0;
};
const MATCH_TIERS=['exact_code','exact_title_alias','whole_phrase','related','semantic'];
const TIER_LABELS={semantic:'유사 기준'},TITLE_WORDS='제목에 낱말 모두 포함',TEXT_WORDS='본문에 낱말이 함께 나옴';
// How far apart, in characters, the words may stand in a text and still speak of one thing.
const WORDS_APART=60;
const SIMILAR_NOTE='입력한 문구가 그대로 들어 있지 않지만 관련 있을 수 있는 기준입니다.';
const LOOKUP_LIMIT=10,LOOKUP_VERSION=5,LOOKUP_ORDER=['score','date','target'];
const aliasNames=record=>String(record.aliases||'').split(/[\n,]/).map(normalizeSearchText).filter(Boolean);
const nameFieldsOf=record=>record.nameFields??[normalizeSearchText(record.title),normalizeSearchText(record.aliases||'')];
// A criterion that names the drug comes before one that only shares its class.
const namesDrug=(record,terms,brand)=>!brand||titleNamesBrand(record.title,brand[0])||
  nameFieldsOf(record).some(field=>terms.some(term=>phraseIn(field,term)));
const exactTitleOrAlias=(record,terms)=>[normalizeSearchText(record.title),...aliasNames(record)].some(name=>
  terms.some(term=>name===term||(koreanPhrase(term)&&compactName(name)===compactName(term))));
const lookupWords=text=>String(text).normalize('NFKC').toLowerCase().match(/[a-z][가-힣]+|[가-힣]+|[a-z0-9]+/g)||[];
const isIndexList=(value,size)=>Array.isArray(value)&&value.every(index=>Number.isInteger(index)&&index>=0&&index<size);
const isPlainObject=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const positiveCounts=(value,names)=>isPlainObject(value)&&Object.keys(value).length===names.length&&
  names.every(name=>Number.isInteger(value[name])&&value[name]>0);
const isStrings=value=>Array.isArray(value)&&value.every(part=>typeof part==='string'&&part.length>0);
const validForms=forms=>isPlainObject(forms)&&Object.values(forms).every(rule=>isPlainObject(rule)&&
  Object.keys(rule).sort().join()==='brand_suffix,query,title'&&isStrings(rule.query)&&rule.query.length>0&&
  isStrings(rule.title)&&isStrings(rule.brand_suffix));
function validScoring(scoring){
  if(!isPlainObject(scoring)||Object.keys(scoring).filter(k=>k!=='benefit').sort().join()!=='aliases,classes,forms,order,terms')return false;
  if(own(scoring,'benefit')&&!positiveCounts(scoring.benefit,['minimum_hits','rarity_denominator']))return false;
  const terms=scoring.terms,counted=['expand_length','offset','scale','words'];
  const classes=scoring.classes;
  return positiveCounts(scoring.aliases,['exact','prefix','prefix_length','scale','targets'])&&validForms(scoring.forms)&&
    isPlainObject(classes)&&Object.keys(classes).sort().join()==='ignored,particles,words'&&
    ['ignored','particles','words'].every(name=>isStrings(classes[name]))&&
    Array.isArray(scoring.order)&&scoring.order.join()===LOOKUP_ORDER.join()&&
    isPlainObject(terms)&&Object.keys(terms).sort().join()==='bigrams,coverage,expand_length,offset,scale,words'&&
    typeof terms.bigrams==='boolean'&&positiveCounts(Object.fromEntries(counted.map(name=>[name,terms[name]])),counted)&&
    Array.isArray(terms.coverage)&&terms.coverage.length===2&&terms.coverage.every(part=>Number.isInteger(part)&&part>0);
}
// The file holds the terms as four columns: the letters shared with the term before, the letters added, the weight, and
// the targets in order of rank. A target number takes two of these digits in the smallest base that reaches every
// target. A weight of 0 is the one that follows from the number of targets listed. The targets of a title term are
// steps from one to the next. The same rule is in contracts/lookup_scoring.py.
const digitValue=[];
for(let code=33,value=0;code<127;code++)if(!'"\\?&=/'.includes(String.fromCharCode(code)))digitValue[code]=value++;
function unpackTerms(columns,size){
  const wrong=()=>new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
  if(columns.length!==4||!columns.slice(0,3).every(Array.isArray)||typeof columns[3]!=='string')throw wrong();
  const [prefixes,suffixes,weights]=columns,lists=prefixes.length?columns[3].split(' '):[],base=Math.ceil(Math.sqrt(size));
  if([suffixes,weights,lists].some(column=>column.length!==prefixes.length))throw wrong();
  const terms=Object.create(null);
  let previous='';
  prefixes.forEach((prefix,row)=>{
    const letters=Array.from(previous),suffix=suffixes[row],text=lists[row],targets=[];
    if(!Number.isInteger(prefix)||prefix<0||prefix>letters.length||typeof suffix!=='string'||!suffix||text.length%2)throw wrong();
    const term=letters.slice(0,prefix).join('')+suffix;
    if(own(terms,term))throw wrong();
    for(let i=0;i<text.length;i+=2)targets.push(digitValue[text.charCodeAt(i)]*base+digitValue[text.charCodeAt(i+1)]);
    terms[term]=[weights[row]||Math.round(Math.log(size/targets.length)*1000),targets];
    previous=term;
  });
  return terms;
}
function unpackTitles(titles){
  if(!isPlainObject(titles))throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
  return Object.fromEntries(Object.entries(titles).map(([term,[weight,steps]])=>{
    let position=-1;
    return [term,[weight,steps.map(step=>position+=step)]];
  }));
}
function checkedLookup(lookup){
  if(!isPlainObject(lookup)||lookup.version!==LOOKUP_VERSION||!Array.isArray(lookup.targets))throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
  if(Array.isArray(lookup.terms))lookup={...lookup,terms:unpackTerms(lookup.terms,lookup.targets.length),title_terms:unpackTitles(lookup.title_terms)};
  const size=lookup.targets.length;
  const valid=lookup.targets.every(target=>Array.isArray(target)&&target.length===2&&typeof target[0]==='string'&&typeof target[1]==='string'&&/^(\d{8})?$/.test(target[1]))&&
    typeof lookup.index_sha256==='string'&&/^[0-9a-f]{64}$/.test(lookup.index_sha256)&&validScoring(lookup.scoring)&&
    ['codes','relations','aliases'].every(name=>isPlainObject(lookup[name])&&Object.values(lookup[name]).every(list=>isIndexList(list,size)))&&
    ['terms','title_terms'].every(name=>isPlainObject(lookup[name])&&Object.values(lookup[name]).every(entry=>Array.isArray(entry)&&entry.length===2&&
      Number.isInteger(entry[0])&&entry[0]>0&&isIndexList(entry[1],size)))&&
    isPlainObject(lookup.forms)&&Object.keys(lookup.forms).every(name=>own(lookup.scoring.forms,name))&&
    Object.values(lookup.forms).every(list=>isIndexList(list,size))&&isIndexList(lookup.formless,size)&&isStrings(lookup.generic)&&
    !['response_feed_runs','response_index_sha256','response_origins_sha256','response_spec','quantity_terms'].some(name=>own(lookup,name));
  if(!valid)throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
  if(!own(lookup,"procedure_names")&&!own(lookup,"procedureMap"))return lookup;
  const pairs=own(lookup,'procedure_names')?lookup.procedure_names:[];
  const procedureMap=new Map();
  if(!Array.isArray(pairs))throw new Error('영문 행위명 목록 형식이 잘못되었습니다.');
  for(const pair of pairs){
    if(!Array.isArray(pair)||pair.length!==2||typeof pair[0]!=='string'||typeof pair[1]!=='string'||
       !/^[A-Za-z][ -~]*$/.test(pair[0])||!/[A-Za-z]{3}/.test(pair[0])||pair[0]!==pair[0].trim()||
       !/[가-힣]/.test(pair[1])||pair[1]!==pair[1].replace(/\s+/g,' ').trim()||/\[[^\]]*\]|\([^)]*\)/.test(pair[1])||
       procedureMap.has(nameKey(pair[0])))throw new Error('영문 행위명 또는 한글 대응명이 잘못되었습니다.');
    procedureMap.set(nameKey(pair[0]),pair);
  }
  return {...lookup,procedureMap};
}
function validFeedRuns(runs){
  return Array.isArray(runs)&&runs.every(run=>
    Array.isArray(run)&&run.length===2&&Number.isInteger(run[0])&&run[0]>=-1&&Number.isInteger(run[1])&&run[1]>0);
}
function responseFeedOrigins(runs,feeds){
  return runs.flatMap(([code,count])=>Array.from({length:count},()=>code<0?null:{source:feeds[code]??null}));
}
function checkedResponseOrigins(origins){
  if(!Array.isArray(origins)||!origins.every(origin=>
      origin===null||isPlainObject(origin)&&Object.keys(origin).length===3&&
      typeof origin.source==='string'&&typeof origin.artifact_sha256==='string'&&/^[a-f0-9]{64}$/.test(origin.artifact_sha256)&&
      Number.isInteger(origin.attachment_ordinal)&&origin.attachment_ordinal>0)){
    throw new Error('진료일 검색 판본 출처 형식을 확인할 수 없습니다.');
  }
  return origins;
}
const own=(object,key)=>Object.prototype.hasOwnProperty.call(object,key);
const compareScores=(a,b)=>{
  for(let i=0;i<a.length;i++)if(a[i]!==b[i])return b[i]-a[i];
  return 0;
};
function rankedScores(lookup,scores){
  return [...scores].sort((a,b)=>compareScores(a[1],b[1])||lookup.targets[b[0]][1].localeCompare(lookup.targets[a[0]][1])||a[0]-b[0]);
}
function aliasScores(lookup,words){
  const rule=lookup.scoring.aliases,scores=new Map();
  const prefixes=words.filter(word=>/^[가-힣]+$/.test(word)&&word.length>=rule.prefix_length);
  for(const [alias,targets] of Object.entries(lookup.aliases)){
    if(!targets.length||targets.length>rule.targets)continue;
    const parts=alias.split(' ');
    const exact=words.some((_,i)=>parts.every((part,j)=>words[i+j]===part));
    const prefix=!exact&&parts.length===1&&prefixes.some(word=>parts[0].startsWith(word));
    if(!exact&&!prefix)continue;
    const score=Math.floor(rule[exact?'exact':'prefix']*rule.scale/targets.length);
    for(const target of targets)if(!scores.has(target)||scores.get(target)[0]<score)scores.set(target,[score]);
  }
  return rankedScores(lookup,scores);
}
const formBases=(scoring,word)=>new Set([word,...scoring.classes.particles
  .filter(particle=>word.endsWith(particle)&&word.length>particle.length).map(particle=>word.slice(0,-particle.length))]);
function queryForms(scoring,words){
  const forms=new Set(),formWords=new Set();
  for(const word of words){
    const bases=formBases(scoring,word);
    for(const [name,rule] of Object.entries(scoring.forms))
      if(rule.query.some(base=>bases.has(base))){forms.add(name);formWords.add(word)}
  }
  return [forms,formWords];
}
function classStem(scoring,word){
  const rule=scoring.classes,names=new Set([...rule.words,...rule.ignored]);
  if(names.has(word))return word;
  for(const particle of rule.particles)
    if(word.endsWith(particle)&&names.has(word.slice(0,-particle.length)))return word.slice(0,-particle.length);
  return word;
}
const classWord=(scoring,word)=>scoring.classes.words.includes(word);
function expandedTerms(lookup,word){
  if(!/[가-힣]/.test(word)||word.length<lookup.scoring.terms.expand_length)return [];
  if(lookup.generic.some(generic=>generic.includes(word)))return null;
  return Object.keys(lookup.terms).filter(term=>!term.includes(' ')&&term.includes(word)).sort();
}
// Read "뇌색전필터", which no criterion writes, as "뇌색전" and "필터" in one criterion.
function compound(lookup,word){
  if(!/^[가-힣]+$/.test(word))return null;
  for(let end=word.length-2;end>1;end--)
    if(own(lookup.terms,word.slice(0,end))&&own(lookup.terms,word.slice(end)))
      return [lookup.terms[word.slice(0,end)],lookup.terms[word.slice(end)]];
  return null;
}
function knownStem(lookup,word){
  const {classes,terms}=lookup.scoring;
  word=classStem(lookup.scoring,word);
  if(own(lookup.terms,word)||own(lookup.title_terms,word)||classWord(lookup.scoring,word))return word;
  const expanded=expandedTerms(lookup,word);
  if(!expanded||expanded.length)return word;
  const ending=[...classes.ignored].sort((a,b)=>b.length-a.length||compareValues(a,b))
    .find(ending=>word.endsWith(ending)&&word.length-ending.length>=terms.expand_length);
  return ending?word.slice(0,-ending.length):word;
}
function contentWords(lookup,phrase){
  const scoring=lookup.scoring,words=lookupWords(phrase).slice(0,scoring.terms.words),[,formWords]=queryForms(scoring,words);
  return [...new Set(words.filter(word=>!formWords.has(word)).map(word=>knownStem(lookup,word)))]
    .filter(word=>word.length>=scoring.terms.expand_length&&!/^[0-9]+$/.test(word)&&
      !lookup.generic.includes(word)&&!scoring.classes.ignored.includes(word));
}
// A Latin word counts only as a whole word: "ct" is not in "Fracture".
const titleHas=(title,word)=>/^[a-z]+$/.test(word)?new RegExp(`(?<![a-z])${word}(?![a-z])`).test(title.normalize('NFKC').toLowerCase()):
  // A lone syllable has to be a word of its own: 당뇨 약 is not 당뇨병용제 약제.
  word.length>1?spacedIn(title,word):new RegExp(`(?<![가-힣])${word}(?![가-힣])`).test(title);
const ASKING=new Set(['급여','기준','급여기준','보험']);
const typedWords=phrase=>lookupWords(phrase).filter(word=>!ASKING.has(word)&&!/^[0-9]+$/.test(word));
// 3제 and 2제 name different criteria, so a number has to be there too. So does a lone letter: 비타민 D, A 형 간염.
const numbersIn=phrase=>[...(normalizeSearchText(phrase).match(/[0-9]+(?:[.~-][0-9]+)*[가-힣a-z%]*/g)||[])
  .map(number=>new RegExp(`(?<![0-9.])${number.replaceAll('.','\\.')}(?![0-9])`)),
  ...lookupWords(phrase).filter(word=>/^[a-z]$/.test(word)).map(word=>new RegExp(`(?<![a-z])${word}(?![a-z])`))];
// The title, and for a regimen the cancer it is filed under: 유방암 paclitaxel, 대장암 oxaliplatin.
function filedTitle(row){
  const cancer=filedCancer(row);
  return [row.title,cancer,...Object.keys(cancerFiled).filter(word=>cancerFiled[word]===cancer)].join(' ');
}
function titleCandidates(lookup,phrase,candidates,rows,state){
  // Titles with every typed word come before those with every word that says something.
  // The first kind needs no related-criteria data, and is the only one when a text already holds the whole phrase.
  const typed=typedWords(phrase);
  // A title rarely says the dosage form, so a query that names one keeps the form-checked order.
  const telling=lookup&&!queryForms(lookup.scoring,lookupWords(phrase))[0].size?contentWords(lookup,phrase):[];
  const sets=[typed,telling].filter(words=>words.length>1&&words.some(word=>word.length>1));
  if(!sets.length||candidates.codes.length||candidates.relations.length)return candidates;
  const numbers=numbersIn(phrase);
  const found=new Map();
  for(const row of rows){
    const title=compactName(row.title),filed=filedTitle(row);
    const held=sets.find(words=>words.every(word=>titleHas(filed,word)));
    if(!held||!numbers.every(number=>number.test(title)))continue;
    const ended=Number(state(row)!=='시행 중'),edition=[ended,-Number(row.effective_date||0),row.sequence||''];
    if(!found.has(row.key)||compareKeys(edition,found.get(row.key).edition)<0)
      found.set(row.key,{row,edition,order:[ended,Number(held!==typed),Array.from(title).length,row.key]});
  }
  return {...candidates,titles:[...found.values()].sort((a,b)=>compareKeys(a.order,b.order)).map(entry=>entry.row)};
}
// A Latin word or a lone syllable has to be a word of its own, as in titleHas.
function wordSpots(text,word){
  const own=/^[a-z]+$/.test(word)?'a-z':/^[가-힣]$/.test(word)?'가-힣':'';
  return own?Array.from(text.matchAll(new RegExp(`(?<![${own}])${word}(?![${own}])`,'g')),match=>[match.index,match.index+word.length]):[...proseSpots(text,word)];
}
// The shortest stretch of a normalized text that holds every word: where each word stands, or null.
function closestWords(text,words){
  if(!words.length)return {spots:[],apart:0};
  const spots=[];
  for(const word of words){
    spots.push(wordSpots(text,word));
    if(!spots.at(-1).length)return null;
  }
  let best,apart=Infinity;
  for(const spot of spots[0]){
    const near=[spot,...spots.slice(1).map(other=>other.reduce((a,b)=>Math.abs(b[0]-spot[0])<Math.abs(a[0]-spot[0])?b:a))];
    const starts=near.map(([start])=>start),span=Math.max(...starts)-Math.min(...starts);
    if(span<apart)[best,apart]=[near,span];
  }
  return {spots:best,apart};
}
// The words a text has to hold: those that say something, or else every typed word but the dosage form and "약".
// None for a lone syllable, which stands for grammar in most texts: "진료과 간", "1년 간", "위 가.".
function textWords(lookup,phrase){
  const words=contentWords(lookup,phrase),[,formWords]=queryForms(lookup.scoring,lookupWords(phrase));
  const typed=typedWords(phrase).filter(word=>!formWords.has(word)&&!lookup.scoring.classes.ignored.includes(word));
  if(/(?<!\S)[가-힣](?!\S)/.test(phrase))return [];
  return words.length>1?words:typed.filter(word=>word.length>1);
}
// When nothing holds the whole phrase: criteria that hold every word that says something, in the title or close
// together in the text. phrases are the official reading and, where notices write it too, what was typed.
// Those in force come first, then the asked dosage form, then a drug if one is asked for, then the criterion whose
// title says the last word (the thing itself: 치매 MRI), more words in the title, words closer together, the shortest title.
// One whose title holds none of the words that say something is only similar: its text may well exclude what was asked.
// When no criterion holds all the words: one word and the criteria that have it in their title. The last word is the
// thing asked about (어깨 MRI); one that too many titles hold gives way to the rarest other. When no title has any, the
// rarest word, unless more criteria write it than a list can stand for (코골이 수술).
function nearestWord(lookup,phrase,rows,state){
  const words=contentWords(lookup,phrase),none={near:'',semantic:[]};
  if(!words.length||words.length===1&&words[0]===phrase)return none;
  const titled=(row,word)=>titleHas(filedTitle(row),word);
  const written=(row,word)=>Boolean(closestWords(row.searchFields?.[1]??normalizeSearchText(row.body),[word]));
  const share=lookup.targets.length*WORD_SHARE;
  for(const [holds,most] of [[titled,share],[written,Math.min(share,3*LOOKUP_LIMIT)]]){
    const found=new Map(words.map(word=>[word,new Map()]));
    for(const row of rows){
      const order=[Number(state(row)!=='시행 중'),-Number(row.effective_date||0),row.key];
      for(const word of words){
        const keys=found.get(word);
        if(holds(row,word)&&(!keys.has(row.key)||compareKeys(order,keys.get(row.key))<0))keys.set(row.key,order);
      }
    }
    const usable=words.filter(word=>found.get(word).size&&found.get(word).size<=most);
    if(!usable.length)continue;
    const near=holds===titled&&usable.includes(words.at(-1))?words.at(-1):usable.reduce((best,word)=>found.get(word).size<found.get(best).size?word:best);
    return {near,semantic:[...found.get(near)].sort((a,b)=>compareKeys(a[1],b[1])).map(([key])=>key)};
  }
  return none;
}
// What the rows have in common, when one word is all: ‘MRI’ 관련.
const nearLabel=word=>word?`‘${/^[a-z0-9-]{2,5}$/.test(word)?word.toUpperCase():word}’ 관련`:TIER_LABELS.semantic;
// A criterion for 고형종양 covers a cancer of any organ: 유방암 양전자방출단층촬영 is also in the criterion for FDG-PET.
function solidCancer(phrase){
  const words=phrase.split(' '),general=words.map(word=>/[가-힣]암$/.test(word)&&word!=='혈액암'?'고형종양':word).join(' ');
  return words.length>1&&general!==phrase?general:'';
}
function textCandidates(lookup,phrases,candidates,rows,state,nearest=nearestWord){
  if(!lookup||candidates.codes.length||candidates.relations.length)return candidates;
  const scoring=lookup.scoring,found=new Map(),keys=targets=>new Set(targets.map(target=>lookup.targets[target][0]));
  for(const [reading,phrase] of [...new Set([...phrases,...phrases.map(solidCancer)].filter(Boolean))].entries()){
    const asked=lookupWords(phrase).slice(0,scoring.terms.words),words=textWords(lookup,phrase);
    const numbers=numbersIn(phrase);
    if(!words.length||words.length+numbers.length<2)continue;
    const [forms,formWords]=queryForms(scoring,asked);
    const shaped=keys([...forms].flatMap(name=>own(lookup.forms,name)?lookup.forms[name]:[])),formless=keys(lookup.formless);
    const drug=forms.size>0||drugAsked(scoring,asked.filter(word=>!formWords.has(word)).map(word=>[word,knownStem(lookup,word)]));
    for(const row of rows){
      if(forms.size&&!shaped.has(row.key)&&!formless.has(row.key))continue;
      const filed=filedTitle(row),rest=words.filter(word=>!titleHas(filed,word));
      const text=rest.length||numbers.length?row.searchFields?.[1]??normalizeSearchText(row.body):'';
      const close=closestWords(text,rest);
      if(!close||close.apart>WORDS_APART||numbers.length&&!numbers.every(number=>number.test(compactName(`${row.title} ${text}`))))continue;
      const ended=Number(state(row)!=='시행 중'),edition=[ended,-Number(row.effective_date||0),row.sequence||''];
      if(!found.has(row.key)||compareKeys(edition,found.get(row.key).edition)<0)
        found.set(row.key,{row,edition,rest,order:[ended,Number(forms.size>0&&!shaped.has(row.key)),
          Number(drug&&!/^(?:\[|hira_onc:)/.test(row.key)),Number(rest.includes(words.at(-1))),rest.length,close.apart,reading,
          Array.from(compactName(row.title)).length,row.key]});
    }
  }
  if(!found.size&&!candidates.titles?.length&&!candidates.semantic.length)return {...candidates,...nearest?.(lookup,phrases[0],rows,state)};
  return {...candidates,texts:[...found.values()].sort((a,b)=>compareKeys(a.order,b.order)).map(({row,rest})=>({row,words:rest})),
    telling:[...new Set(phrases.flatMap(phrase=>contentWords(lookup,phrase)))]};
}
// The finder says which criteria answer a query, and the words in their titles and texts say in which order. words are the
// word rules of heads.json and places the finder's positions by key, so the first rows and the full index give one order.
// A title that holds every typed word leads, listed or not. What else holds every word comes last: more. lookup is null when a text already holds the whole phrase.
// A word typed together (관절주사) is read apart when these criteria write its parts.
function nearCandidates(words,places,lookup,phrases,candidates,rows,state,everyday={}){
  const keys=[...places.keys()],listed=rows.filter(row=>places.has(row.key)),texts=listed.map(row=>row.searchFields?`${row.searchFields[0]} ${row.searchFields[1]}`:normalizeSearchText(`${row.title} ${row.body}`));
  const at=positions=>keys.flatMap((key,index)=>positions.includes(places.get(key))?[index]:[]);
  const few={scoring:words.scoring,generic:words.generic,title_terms:{},targets:keys.map(key=>[key]),formless:at(words.formless),
    forms:Object.fromEntries(Object.entries(words.forms).map(([name,positions])=>[name,at(positions)])),
    terms:Object.create(null)};
  // Only a word that shares two letters in a row with the query can matter, and the texts are long.
  const seen=new Set(),read=asked=>{
    const pairs=[...new Set(asked.flatMap(phrase=>Array.from(phrase.matchAll(/(?=([가-힣]{2}))/g),match=>match[1])))].filter(pair=>!seen.has(pair));
    if(!pairs.length)return;
    pairs.forEach(pair=>seen.add(pair));
    const holding=new RegExp(`[가-힣]*(?:${pairs.join('|')})[가-힣]*`,'g');
    for(const word of new Set(texts.flatMap(text=>text.match(holding)||[])))for(const known of formBases(words.scoring,word))few.terms[known]=1;
  };
  read([...phrases,...phrases.map(phrase=>officialPhrase(everyday,phrase)),...phrases.map(solidCancer)]);
  const apart=phrases.map(phrase=>wordsApart(few,phrase,everyday));
  const asked=[...new Set([officialPhrase(everyday,apart[0]),...apart])];
  read([...asked,...asked.map(solidCancer)]);
  for(const word of asked.flatMap(lookupWords).map(word=>classStem(words.scoring,word)))if(texts.some(text=>text.includes(word)))few.terms[word]=1;
  // The finder has already said which criteria are near, so the nearest word is not looked for.
  const both=(lookup,phrases,rows)=>textCandidates(lookup,phrases,titleCandidates(lookup,phrases[0],candidates,rows,state),rows,state,null);
  const near=both(few,asked,listed),more=lookup?both(lookup,phrases,rows.filter(row=>!places.has(row.key))):{};
  const whole=titleCandidates(null,asked[0],candidates,rows,state).titles||[],titles=new Map();
  for(const ended of [false,true])for(const row of [...whole,...near.titles||[]])if((state(row)!=='시행 중')===ended&&!titles.has(row.key))titles.set(row.key,row);
  return {...near,titles:[...titles.values()],semantic:candidates.semantic,near:candidates.near,more:[...more.titles||[],...more.texts||[]].map(entry=>entry.row||entry)};
}
// A criterion in force that the phrase names. Without one, a title that holds every word of the query leads.
const namedInForce=(record,phrase,state)=>state(record)==='시행 중'&&nameFieldsOf(record).some(field=>phraseIn(field,phrase));
function searchWords(lookup,phrase){
  const words=lookup?contentWords(lookup,phrase):[];
  return [...new Set([...(words.length>1?[words.join(' ')]:[]),...words])].filter(word=>word!==phrase);
}
const WORD_LIMIT=3,WORD_SHARE=.05;
const offeredWords=(found,total)=>found.filter(([,count])=>count>0&&count<=total*WORD_SHARE).slice(0,WORD_LIMIT);
const termPoints=(rule,[weight,posting])=>
  new Map(posting.map((target,position)=>[target,Math.floor(weight*rule.scale/(rule.offset+position))]));
// "치매약" and "B형간염 약" ask for a drug, not for a test that names the disease.
const drugAsked=({classes:{ignored}},stems)=>stems.some(([word,stem])=>ignored.includes(stem)||
  stem!==word&&word.startsWith(stem)&&ignored.includes(word.slice(stem.length)));
function termScores(lookup,allWords){
  const rule=lookup.scoring.terms,terms=lookup.terms;
  const [forms,formWords]=queryForms(lookup.scoring,allWords);
  const ignored=new Set(lookup.scoring.classes.ignored);
  const stems=allWords.filter(word=>!formWords.has(word)).map(word=>[word,knownStem(lookup,word)]);
  const drug=drugAsked(lookup.scoring,stems);
  const words=stems.map(([,stem])=>stem).filter(stem=>!ignored.has(stem));
  const unique=[...new Set(words)];
  const bigrams=rule.bigrams?words.slice(1).map((word,i)=>words[i]+' '+word):[];
  const scores=new Map(),evidence=new Map(),required=[];
  let total=0;
  for(const key of new Set([...unique,...bigrams])){
    let sources,halves;
    if(own(terms,key))sources=[key];
    else if(key.includes(' ')||own(lookup.title_terms,key))continue;
    else{
      sources=expandedTerms(lookup,key);
      if(sources&&!sources.length&&classWord(lookup.scoring,key))return [];
      if(!sources)continue;
      if(!sources.length&&!(halves=compound(lookup,key)))continue;
    }
    const best=new Map();
    for(const source of sources)for(const [target,score] of termPoints(rule,terms[source]))
      best.set(target,Math.max(best.get(target)||0,score));
    if(halves){
      const [first,second]=halves.map(half=>termPoints(rule,half));
      for(const [target,score] of first)if(second.has(target))best.set(target,score+second.get(target));
      if(!best.size)continue;
    }
    for(const [target,score] of best)scores.set(target,(scores.get(target)||0)+score);
    if(!key.includes(' ')){
      const weight=halves?Math.max(...halves.map(([weight])=>weight)):Math.min(...sources.map(source=>terms[source][0]));
      total+=weight;
      for(const target of best.keys())evidence.set(target,(evidence.get(target)||0)+weight);
      if(classWord(lookup.scoring,key))required.push(new Set(best.keys()));
    }
  }
  const [needed,of]=rule.coverage,passing=new Map();
  for(const [target,score] of scores)
    if(total&&(evidence.get(target)||0)*of>=total*needed&&required.every(shown=>shown.has(target)))passing.set(target,score);
  for(const word of unique){
    if(!own(lookup.title_terms,word))continue;
    const [weight,targets]=lookup.title_terms[word];
    for(const target of targets)if(passing.has(target))passing.set(target,passing.get(target)+Math.floor(weight*rule.scale/rule.offset));
  }
  const shown=new Map([...passing.keys()].map(target=>[target,new Set()]));
  for(const [name,targets] of Object.entries(lookup.forms))for(const target of targets)if(shown.has(target))shown.get(target).add(name);
  // A drug criterion comes first when its title names the disease, or when another drug of its efficacy class also
  // matches: aspirin mentions 비만, but it is no 비만약. The key of a drug criterion is its class and title.
  const classOf=target=>lookup.targets[target][0].match(/^(?:\[[0-9]{3}\]|hira_onc:)/)?.[0],classes=new Map();
  if(drug)for(const target of passing.keys())classes.set(classOf(target),(classes.get(classOf(target))||0)+1);
  const askedDrug=target=>{
    const key=lookup.targets[target][0];
    // 당뇨병용제 is the general criterion, 당뇨병용제 + 고지혈증 복합경구제 a narrower one.
    return drug?[key.startsWith('[')&&unique.some(word=>key.includes(word))?Math.max(1000-Array.from(key).length,1):0,Number(Boolean(classOf(target))&&classes.get(classOf(target))>1)]:[0,0];
  };
  const ranked=[],formless=new Set(lookup.formless);
  for(const [target,score] of passing){
    const matching=[...shown.get(target)].some(name=>forms.has(name));
    if(!forms.size||matching||formless.has(target))ranked.push([target,[matching?1:0,...askedDrug(target),score]]);
  }
  return rankedScores(lookup,ranked);
}
function criterionCodePostings(rows){
  const postings=new Map();
  for(const row of rows)for(const code of row.cited_codes||[]){
    if(!postings.has(code))postings.set(code,new Set());
    postings.get(code).add(row.key);
  }
  return postings;
}
// typed is the reader's own word (허리) where the phrase has the official one (요추): it finds the similar criteria
// when the official word finds none.
function lookupCandidates(lookup,terms,postings,typed=''){
  const code=codeKey(terms[0]||'')||terms[0];
  const posted=postings?.get(code)||[];
  if(!lookup||!terms.length)return {codes:[...posted].sort(),relations:[],semantic:[]};
  const phrase=terms[0],key=index=>lookup.targets[index][0];
  const exact=(name,query)=>own(lookup[name],query)?lookup[name][query].map(key):[];
  const similar=text=>{
    const words=lookupWords(text).slice(0,lookup.scoring.terms.words);
    return [...aliasScores(lookup,words),...termScores(lookup,words)].map(([target])=>key(target));
  };
  let ranked=similar(phrase);
  if(!ranked.length)ranked=similar(typed);
  return {codes:[...new Set([...posted,...exact('codes',code)])].sort(),
    relations:exact('relations',phrase),semantic:[...new Set(ranked)]};
}
// The words that can find a benefit criterion by its text, or null when that search does not apply.
function benefitWords(lookup,phrase,candidates){
  const scoring=lookup?.scoring,rule=scoring?.benefit;
  if(!rule||candidates.codes.length||candidates.relations.length||codeKey(phrase)||
     candidates.semantic.length&&!candidates.semantic[0].startsWith('mohw_benefit:'))return null;
  const terms=scoring.terms,unique=[...new Set(lookupWords(phrase))];
  if(unique.length>terms.words||queryForms(scoring,unique)[0].size)return null;
  const words=unique.filter(w=>w.length>=terms.expand_length&&!/^[0-9]+$/.test(w)&&
    !lookup.generic.includes(w)&&!scoring.classes.ignored.includes(classStem(scoring,w)));
  return words.length<rule.minimum_hits||words.some(w=>classWord(scoring,classStem(scoring,w)))?null:words;
}
function benefitCandidates(lookup,phrase,candidates,rows,state){
  const words=benefitWords(lookup,phrase,candidates);
  if(!words)return candidates;
  const {terms,benefit:rule}=lookup.scoring;
  const [needed,of]=terms.coverage,frequencies=new Map(words.map(w=>[w,0])),matches=[];
  let count=0;
  for(const row of rows){
    if(row.series!=='mohw_benefit')continue;
    count++;
    const title=row.searchFields[0].replaceAll(' ',''),body=row.searchFields[1].replaceAll(' ','');
    const hits=words.filter(w=>title.includes(w)||body.includes(w));
    for(const w of hits)frequencies.set(w,frequencies.get(w)+1);
    if(hits.length*of>=words.length*needed&&state(row)==='시행 중'&&
       hits.filter(w=>!hits.some(other=>w!==other&&other.includes(w))).length>=rule.minimum_hits)
      matches.push({hits,title,key:row.key});
  }
  const threshold=Math.ceil(count/rule.rarity_denominator);
  const ranked=matches.filter(({hits})=>hits.some(w=>frequencies.get(w)<=threshold))
    .map(({hits,title,key})=>[-hits.length,-hits.filter(w=>title.includes(w)).length,key]).sort(compareKeys);
  if(!ranked.length)return candidates;
  const best=new Set(ranked.filter(r=>r[0]===ranked[0][0]&&r[1]===ranked[0][1]).map(r=>r[2]));
  const existing=candidates.semantic;
  if(existing.slice(0,LOOKUP_LIMIT).some(key=>best.has(key)))return candidates;
  return {...candidates,semantic:[...new Set([...best,...existing])]};
}
function groupCriteria(records,terms=[],candidates={codes:[],relations:[],semantic:[]},recordsOf=()=>[],brand=null){
  const groups=new Map(groupsBy(records,'key').map(items=>[items[0].key,items.sort(byNewest)]));
  const direct=new Set(groups.keys()),codes=new Set(candidates.codes);
  const tierOf=(key,items)=>{
    if(codes.has(key))return 'exact_code';
    if(!direct.has(key))return 'related';
    const exact=brand?criterionMatchesBrand(items[0],brand):items.some(record=>exactTitleOrAlias(record,terms));
    return exact?'exact_title_alias':'whole_phrase';
  };
  for(const key of [...candidates.codes,...candidates.relations]){
    if(groups.has(key))continue;
    const items=recordsOf(key);
    if(items.length)groups.set(key,[...items].sort(byNewest));
  }
  const ranks=new Map();
  for(const [key,items] of groups){
    items.tier=tierOf(key,items);
    ranks.set(items,items.tier==='whole_phrase'?items.reduce((rank,record)=>Math.max(rank,criterionRank(record,terms)),0):
      items.tier==='exact_title_alias'?Number(namesDrug(items[0],terms,brand)):0);
  }
  const ordered=[...groups.values()].sort((a,b)=>MATCH_TIERS.indexOf(a.tier)-MATCH_TIERS.indexOf(b.tier)||
    ranks.get(b)-ranks.get(a)||byNewest(a[0],b[0]));
  const similar=[];
  for(const key of candidates.semantic){
    if(similar.length>=LOOKUP_LIMIT)break;
    if(groups.has(key))continue;
    const items=recordsOf(key);
    if(!items.length)continue;
    const group=[...items].sort(byNewest);
    group.tier='semantic';
    groups.set(key,group);
    similar.push(group);
  }
  return [...ordered,...similar];
}
function compareValues(a,b){
  if(a===b)return 0;
  if(typeof a==='number')return a-b;
  if(!/[\uD800-\uDBFF]/.test(a+b))return a<b?-1:1;
  const left=Array.from(a),right=Array.from(b);
  for(let i=0;i<Math.min(left.length,right.length);i++){
    if(left[i]!==right[i])return left[i].codePointAt(0)-right[i].codePointAt(0);
  }
  return left.length-right.length;
}
const compareKeys=(a,b)=>{
  for(let index=0;index<a.length;index++){
    const comparison=compareValues(a[index],b[index]);
    if(comparison)return comparison;
  }
  return 0;
};
const titleRemarks=/\([^()]*\)|^\s*[가-힣]{1,2}[0-9]{1,4}(?:-[0-9]+)?[가-힣]?(?:\([0-9]+\))?(?=\s|[가-힣]{2})/g;
// How a thing is billed, not whether it is covered.
const billing=/산정|수가/;
const titleEnd=/(?:의|시)?\s*(?:(?:세부|요양급여|급여|인정|수가)\s*)*(?:기준|산정방법|여부)$|(?:치료제|약제|병용제)$/;
// The letters a title has beside its code, remarks in brackets and an ending such as "의 급여기준" or "치료제". A phrase
// that starts no word of the title, or stands in a remark, asks for something wider: omeprazole is not esomeprazole.
function titleLength(title,phrase){
  if(startsWord(title,phrase)&&/^\s*[가-힣]{1,2}[0-9]/.test(phrase)&&compactName(title).startsWith(compactName(phrase)))return 0;
  let name=title.replace(titleRemarks,' ').replace(/\s+/g,' ').trim().replace(titleEnd,'');
  const named=compactName(title).includes(`(${compactName(phrase)})`);
  if(!phraseIn(normalizeSearchText(name),phrase)&&!named)name=title;
  return Array.from(compactName(name)).length+(billing.test(title)&&!billing.test(phrase)?20:0)+
    (named||startsWord(name,phrase)?0:/[a-z]/.test(phrase)?1000:insideWord(name,phrase)?40:3);
}
function rankPublished(records,phrase,candidates,recordsOf,{brand,assignments,qualifies,code,state,navigational=new Map(),typed=''}){
  const memberKey=record=>[Number(state(record)!=='시행 중'),-Number(record.sortEffective||record.effective_date||0),
    record.key,record.sequence,record.attachment_ordinal||0];
  const memberOrder=(a,b)=>compareKeys(memberKey(a),memberKey(b));
  // The typed name counts where the official one says nothing: an old alias must not lift an ended criterion.
  // It comes after the same match for the official one: PAH is 폐동맥고혈압 before it is a clearance test.
  // A title in force that writes the everyday word itself comes before one with the official word: 틀니 before 의치.
  function match(record){
    const found=matchOf(record,phrase);
    if(found[0]===2&&typed&&!/[a-z]/.test(phrase+typed)&&state(record)==='시행 중'&&phraseIn(nameFieldsOf(record)[0],typed))return [2,-6.25,'제목 문구 일치'];
    if(!typed||found[0]!==2||found[1]!==-1)return found;
    const [tier,rank,reason]=matchOf(record,typed);
    return [tier,rank+.5,reason];
  }
  function matchOf(record,phrase){
    if(assignments.get(record.key)&&record.sequence.endsWith(assignments.get(record.key)))return [0,0,'코드 일치'];
    const navigation=navigational.get(record.key);
    if(code&&navigation&&record.sequence.endsWith(navigation)){
      const titleCode=normalizeSearchText(record.title).split(' ')[0];
      if(titleCode===code)return [0,1,'코드 이력 일치'];
      if(titleCode.startsWith(code)&&/^주\d*$/.test(titleCode.slice(code.length)))return [0,2,'하위 코드 일치'];
    }
    if(code&&record.notice_number===code&&record.series!=='hira_onc')return [0,0,'고시번호 일치'];
    if(brand?criterionMatchesBrand(record,brand):exactTitleOrAlias(record,[phrase])){
      const label=exactTitleOrAlias({...record,aliases:''},[phrase])?'제목 일치':'다른 이름으로 일치';
      return [1,namesDrug(record,[phrase],brand)?0:1,label];
    }
    if(code&&record.cited_codes?.includes(code))return [2,-2,'본문에서 코드 언급'];
    const [title,aliases]=nameFieldsOf(record);
    // A cancer names its drugs before a test or material for it.
    if(namesCancer(record,phrase))return [2,state(record)==='시행 중'?-6.5:-3.5,'암종 일치'];
    if(phraseIn(title,phrase))return [2,-6,'제목 문구 일치'];
    if(phraseIn(aliases,phrase))return [2,-4,'다른 이름에 포함'];
    if(proseIn(record.searchFields?.[1]??normalizeSearchText(record.body),phrase))return [2,-3,'본문 문구 일치'];
    if(navigational.get(record.key)&&record.sequence.endsWith(navigational.get(record.key)))
      return [2,-2,'기준명·코드 근거 연결'];
    return [2,-1,'검색 문구 일치'];
  }
  const found=new Map(groupsBy(records.filter(qualifies),'key').map(rows=>[rows[0].key,rows]));
  for(const key of new Set([...assignments.keys(),...navigational.keys(),...candidates.codes])){
    const matching=recordsOf(key).filter(record=>qualifies(record)&&
      (record.sequence.endsWith(assignments.get(key)||navigational.get(key)||'\0')||record.cited_codes?.includes(code)));
    const current=found.get(key)||[];
    for(const record of matching)if(!current.includes(record))current.push(record);
    found.set(key,current);
  }
  const ranked=[];
  for(const [key,matching] of found){
    if(!matching.length)continue;
    const bestKey=record=>[...match(record).slice(0,2),...memberKey(record)];
    const best=[...matching].sort((a,b)=>compareKeys(bestKey(a),bestKey(b)))[0];
    const [tier,weight,label]=match(best),editions=recordsOf(key);
    const qualifying=editions.filter(qualifies).sort(memberOrder);
    const representativeKey=record=>{
      const [active,...order]=memberKey(record);
      return [active,matching.includes(record)?match(record)[0]:MATCH_TIERS.length,...order];
    };
    const representative=[...editions].sort((a,b)=>compareKeys(representativeKey(a),representativeKey(b)))[0];
    const first=qualifying.includes(representative)?representative:qualifying[0];
    const members=[first,...qualifying.filter(record=>record!==first),...editions.filter(record=>!qualifies(record)).sort(memberOrder)];
    Object.assign(members,{tier:tier===0&&weight>0?'whole_phrase':MATCH_TIERS[tier],matchType:label,matched:best,representative});
    // The criterion for the thing itself has the shortest title: 고혈압약제 before 고혈압치료제 + 고지혈증 치료제 복합경구제.
    const [ended,...newest]=memberKey(best);
    ranked.push([[tier,weight,ended,tier===2&&(weight===-6||weight===-6.25)?titleLength(best.title,weight===-6?phrase:typed):0,...newest],members]);
  }
  // These are asked for only when no criterion in force is named by the phrase, so they come before a mention in a text.
  const titles=new Map((candidates.titles||[]).map((row,index)=>[row.key,[2,state(row)==='시행 중'?-7:-4.5,index]]));
  for(const entry of ranked)if(entry[0][0]===2)entry[0]=titles.get(entry[1][0].key)||entry[0];
  for(const row of candidates.titles||[]){
    if(found.get(row.key)?.length)continue;
    const editions=recordsOf(row.key),matching=editions.filter(qualifies).sort(memberOrder);
    if(!matching.length)continue;
    found.set(row.key,matching);
    const members=[...matching,...editions.filter(record=>!qualifies(record)).sort(memberOrder)];
    Object.assign(members,{tier:'whole_phrase',matchType:TITLE_WORDS,matched:row,representative:matching[0]});
    ranked.push([titles.get(row.key),members]);
  }
  const titled=row=>(candidates.telling||[]).some(word=>titleHas(filedTitle(row),word));
  for(const [index,{row,words}] of (candidates.texts||[]).entries()){
    if(found.get(row.key)?.length||!titled(row))continue;
    const editions=recordsOf(row.key),matching=editions.filter(qualifies).sort(memberOrder);
    if(!matching.length)continue;
    found.set(row.key,matching);
    const members=[...matching,...editions.filter(record=>!qualifies(record)).sort(memberOrder)];
    Object.assign(members,{tier:'whole_phrase',matchType:TEXT_WORDS,matched:row,representative:matching[0],words});
    ranked.push([[2,state(row)==='시행 중'?0:1,index],members]);
  }
  const ordered=ranked.sort((a,b)=>compareKeys(a[0],b[0])).map(entry=>entry[1]);
  for(const key of candidates.relations||[]){
    if(found.get(key)?.length)continue;
    const editions=recordsOf(key),matching=editions.filter(qualifies).sort(memberOrder);
    if(!matching.length)continue;
    found.set(key,matching);
    const members=[...matching,...editions.filter(record=>!qualifies(record)).sort(memberOrder)];
    Object.assign(members,{tier:'related',matchType:'관련 기준',matched:matching[0],representative:matching[0]});
    ordered.push(members);
  }
  const similar=[],texts=candidates.texts||[];
  // A title that writes the word comes before a text that writes every word, and both before the rest. A regimen that is
  // only filed under the cancer waits: 폐암 검사 asks for the test.
  const written=row=>(candidates.telling||[]).some(word=>titleHas(row.title,word));
  const named=texts.length?candidates.semantic.filter(key=>recordsOf(key).some(written)):[];
  const {found:finder}=candidates;
  for(const key of finder||new Set([...named,...texts.map(({row})=>row.key),...candidates.semantic])){
    if(similar.length>=LOOKUP_LIMIT)break;
    if(found.get(key)?.length)continue;
    const records=recordsOf(key).filter(qualifies).sort(memberOrder);
    if(records.length&&!filesOpposite(records[0],phrase)){
      Object.assign(records,{tier:'semantic',matchType:nearLabel(finder?'':candidates.near),matched:records[0],representative:records[0]});
      similar.push(records);
    }
  }
  // Of the closest rows, those in force on the care date come first. Each part keeps its order by score.
  const applies=rows=>state(rows[0])==='시행 중',more=[];
  for(const row of candidates.more||[]){
    if(more.length>=LOOKUP_LIMIT)break;
    if(found.get(row.key)?.length||similar.some(([first])=>first.key===row.key)||more.some(([first])=>first.key===row.key))continue;
    const records=recordsOf(row.key).filter(qualifies).sort(memberOrder);
    if(!records.length||filesOpposite(records[0],phrase))continue;
    more.push(Object.assign(records,{tier:'semantic',matchType:nearLabel(''),matched:records[0],representative:records[0]}));
  }
  return [...ordered,...similar.filter(applies),...similar.filter(rows=>!applies(rows)),...more];
}
// Kept column-oriented as shipped (build_site.encode_mfds_index): building ~40k row objects is too slow on
// mobile. Use materializeMfds for rows being drawn.
function buildMfdsIndex(index){
  const names=index.item_name,n=names.length,brands=new Array(n),nameKeys=new Array(n);
  for(let r=0;r<n;r++){nameKeys[r]=normalizeSearchText(names[r]);brands[r]=brandName(nameKeys[r])}
  const column=name=>({table:index.dicts[name],ids:Int32Array.from(index[name])});
  const entp=column('entp_name'),ingr=column('main_item_ingr'),ingrEng=column('main_item_ingr_eng'),permit=column('permit_date'),withdrawn=column('withdrawn');
  const lower=table=>table.map(value=>normalizeSearchText(String(value)));
  return {n,names,brands,nameKeys,seqs:index.item_seq,revisions:index.revision_count,detailVersions:index.detail_version,entp,ingr,ingrEng,permit,withdrawn,
          group:Int32Array.from(index.content_group),
          entpLow:lower(entp.table),ingrLow:lower(ingr.table),ingrEngLow:lower(ingrEng.table)};
}
// Short Latin terms count only at the start of a Latin word, so mri does not find DOMRID. mfds_indexes.term_in agrees.
const termIn=term=>{
  if(!/^[a-z]{2,4}$/.test(term))return text=>text.includes(term);
  const start=new RegExp('(?<![a-zà-öø-ɏ])'+term);
  return text=>text.includes(term)&&start.test(text);
};
// Returns [tier, row] pairs sorted by tier: 0 brand, 1 brand prefix, 2 product name, 3 maker or ingredient.
function matchMfds(index,terms){
  if(!terms.length)return[];
  const found=terms.map(term=>[term,termIn(term)]);
  const dictionaryHits=low=>{const out=new Uint8Array(low.length);
    for(let i=0;i<low.length;i++){const value=low[i];
      for(const [,has] of found)if(has(value)){out[i]=1;break}}
    return out};
  const entpHit=dictionaryHits(index.entpLow),ingrHit=dictionaryHits(index.ingrLow),ingrEngHit=dictionaryHits(index.ingrEngLow);
  const matches=[];
  for(let r=0;r<index.n;r++){
    const brand=index.brands[r];
    let tier=4;
    for(const term of terms)if(brand===term){tier=0;break}
    if(tier===4)for(const term of terms)if(brand.startsWith(term)){tier=1;break}
    if(tier===4){const nameKey=index.nameKeys[r];for(const [term,has] of found)if(has(nameKey)){
      const end=nameKey.indexOf(term)+term.length;
      if(/^[가-힣]주$/.test(term)&&(!nameKey[end]||/[0-9(\s]/.test(nameKey[end])))continue;
      tier=2;break;
    }}
    if(tier===4&&(entpHit[index.entp.ids[r]]||ingrHit[index.ingr.ids[r]]||ingrEngHit[index.ingrEng.ids[r]]))tier=3;
    if(tier<4)matches.push([tier,r]);
  }
  return matches.sort((a,b)=>a[0]-b[0]);
}
function materializeMfds(index,row,tier){
  const seq=index.seqs[row];
  return {item_seq:seq,item_name:index.names[row],entp_name:index.entp.table[index.entp.ids[row]],
    main_item_ingr:index.ingr.table[index.ingr.ids[row]],
    main_item_ingr_eng:index.ingrEng.table[index.ingrEng.ids[row]],
    permit_date:index.permit.table[index.permit.ids[row]],
    revision_count:index.revisions[row],detail_version:index.detailVersions[row],withdrawn:index.withdrawn.table[index.withdrawn.ids[row]],
    source_url:MFDS_DETAIL_URL+encodeURIComponent(seq),
    brand:index.brands[row],nameKey:index.nameKeys[row],tier};
}
// 'A|B' -> ['A', 'B'] (the build already removed ingredient codes and repeats).
const ingredientParts=raw=>String(raw||'').split('|').filter(Boolean);
const ingredientLabel=raw=>ingredientParts(raw).join(' + ')||'성분 미상';
// Ingredient name without salt, hydrate and formulation words, so salt variants share a heading
// (다파글리플로진프로판디올수화물 -> 다파글리플로진). suffixes is build_site.PRODUCT_STRIPPED, longest first. A stem
// ending in 산, 화 or 소 is an acid or inorganic name, and there the salt is the drug itself (알긴산나트륨,
// 수산화마그네슘, 탄산수소나트륨).
function productBase(label,suffixes){
  label=label.replace(/\s*\([^()]*\)$/,'').trim()||label;
  label=(label.startsWith('미분화')?label.slice(3):label).trim()||label;
  for(;;){
    const suffix=suffixes.find(s=>label.endsWith(s)),rest=suffix?label.slice(0,-suffix.length).trimEnd():'';
    if(!suffix||rest.replace(/\s/g,'').length<3||!/[가-힣]/.test(rest)||/[산화소]$/.test(rest))return label.replace(/(?<=[가-힣])[\d.]+$/,'');
    label=rest;
  }
}
// Parts repeat across thousands of ingredient values, so each is worked out once per suffix list.
const baseCache=new WeakMap();
function cachedBase(part,suffixes){
  let cache=baseCache.get(suffixes);if(!cache){cache=new Map();baseCache.set(suffixes,cache)}
  let base=cache.get(part);if(base===undefined){base=productBase(part,suffixes);cache.set(part,base)}
  return base;
}
// Parts are sorted so one combination has one heading whatever order the permit lists them in.
const productBaseLabel=(raw,suffixes)=>[...new Set(ingredientParts(raw).map(part=>cachedBase(part,suffixes)))].sort().join('|');
const DOSAGE_FORM=/^(?:정|필름코팅정|캡슐|경질캡슐|연질캡슐|산|과립|시럽|액|내복액|현탁액|주|주사|주사액|점안액|점비액|크림|연고|겔|패취|패치|좌약)$/;
function productForm(text){
  const form=compactName(text).match(permitFormEnd)?.[0]||'';
  return ['주사','주사액','주사제'].includes(form)?'주':form;
}
function permitSearchTerm(phrase,aliases){
  const [name,wanted]=productQuery(phrase);
  if(wanted)return name.replace(permitFormEnd,'');
  if(!own(aliases,name))return phrase;
  const base=name.replace(productFormEnd,'');
  return own(aliases,base)&&aliases[base]===aliases[name]?base:name;
}
function strengthPermits(index,matches,query){
  const [name,wanted]=productQuery(query),requested=name.replace(permitFormEnd,''),form=productForm(name);
  const candidates=matches.map(([tier,row])=>{
    const [stem,dose]=permitLabel(index.names[row]),formulation=productForm(stem);
    const named=stem.replace(permitFormEnd,'')===requested&&(!form||formulation===form);
    const ingredients=ingredientParts(index.ingr.table[index.ingr.ids[row]]);
    const ingredient=!form&&ingredients.some(part=>compactName(part).replace(/장용과립$/,'')===requested);
    const exact=(named||ingredient)&&!!dose&&!wanted.startsWith(':')&&dose.split(',').includes(wanted);
    const family=named&&formulation&&ingredients.length?JSON.stringify([formulation,[...new Set(ingredients)].sort()]):'';
    return {match:[tier,row],dose,related:named||ingredient,formMatch:form&&named,family,exact};
  });
  const anchor=candidates.find(row=>row.exact&&row.family)||candidates.find(row=>row.dose&&row.family);
  const groups={exact:[],incomplete:[],different:[],similar:[]},ingredientExact=[],relatedForm=[];
  for(const row of candidates){
    if(row.exact)(row.family?groups.exact:ingredientExact).push(row.match);
    else if(row.related&&incompleteCombinationDose(row.dose,wanted))groups.incomplete.push(row.match);
    else if(row.dose&&anchor?.family&&row.family===anchor.family)groups.different.push(row.match);
    else if(row.match[0]<3||row.related)(row.formMatch?relatedForm:groups.similar).push(row.match);
  }
  groups.exact.push(...ingredientExact);
  groups.similar.unshift(...relatedForm);
  const related=candidates.filter(row=>row.related);
  const uncertain=wanted.startsWith(':')||!related.length||related.some(row=>!row.dose);
  return {groups,uncertain};
}
function baseProductRows(index,matches,query){
  const rows=new Set();
  if(!query)return rows;
  for(const [tier,row] of matches){
    if(tier>1)break;
    const suffix=index.brands[row].slice(query.length).trim();
    if(suffix&&!DOSAGE_FORM.test(suffix))continue;
    if(index.ingrLow[index.ingr.ids[row]].includes(query)||index.ingrEngLow[index.ingrEng.ids[row]].includes(query))continue;
    rows.add(row);
  }
  return rows;
}
// Groups by ingredient name without salts (productBase), then by identical current indication. Ordered by best
// tier, single ingredients before combinations. Names are worked out once per distinct ingredient.
function indicationGroups(index,matches,suffixes=[],baseRows){
  const byIngredient=new Map(),rankOf=new Map(),labelOf=new Map();
  const baseIngredients=new Set(),baseBuckets=new Set();
  for(const match of matches){
    const row=match[1],id=index.ingr.ids[row];
    let label=labelOf.get(id);
    if(label===undefined){label=ingredientLabel(productBaseLabel(index.ingr.table[id],suffixes));labelOf.set(id,label);
      if(!rankOf.has(label))rankOf.set(label,match[0]*2+(label.includes(' + ')?1:0))}
    let groups=byIngredient.get(label);
    if(!groups){groups=new Map();byIngredient.set(label,groups)}
    const contentId=index.group[row];
    let bucket=groups.get(contentId);
    if(!bucket){bucket=[];groups.set(contentId,bucket)}
    bucket.push(match);
    if(baseRows?.has(row)){baseIngredients.add(label);baseBuckets.add(bucket)}
  }
  // Oldest permit first, then name. Permit dates are fixed-width digits and rows are already in name order
  // (build_site sorts them), so plain comparisons do; localeCompare was the slowest step for broad terms.
  const permitOf=row=>index.permit.table[index.permit.ids[row]]||'99999999';
  const byPermit=(a,b)=>{const pa=permitOf(a[1]),pb=permitOf(b[1]);return pa<pb?-1:pa>pb?1:a[1]-b[1]};
  return [...byIngredient].sort((a,b)=>Number(baseIngredients.has(b[0]))-Number(baseIngredients.has(a[0]))||
    rankOf.get(a[0])-rankOf.get(b[0])).map(([ingredient,groups])=>({
    ingredient,groups:[...groups.values()].sort((a,b)=>Number(baseBuckets.has(b))-Number(baseBuckets.has(a)))
      .map(bucket=>bucket.sort(byPermit))
  }));
}
// The whole input is one phrase (lowercased, spaces collapsed); input without a letter or digit searches nothing.
// Kept as a one-element list so matching code takes the same shape for criteria and products.
const searchTerms=text=>{const phrase=normalizeSearchText(text);return /[\p{L}\p{N}]/u.test(phrase)?[phrase]:[]};
// Dates and notice numbers ('2026-06-01', '고시 제2026-117호') name criteria, never products.
const NOTICE_TERM=/^(\d{4}-\d{2}-\d{2}|\d{8}|(고시 )?제?\d{4}-\d+호?)$/;
const productTerms=terms=>terms.filter(term=>Array.from(term).length>=MIN_PRODUCT_TERM&&!NOTICE_TERM.test(term));
const CASE_STABLE_GRAM=/^[0-9a-zㄱ-ㆎ一-鿿가-힣]{2}$/u;
function gramsOf(term){const chars=Array.from(term),grams=new Set();for(let i=0;i+1<chars.length;i++){const gram=chars[i]+chars[i+1];if(CASE_STABLE_GRAM.test(gram))grams.add(gram)}return[...grams]}
const gramBucket=(gram,buckets=GRAM_BUCKETS)=>{const[a,b]=Array.from(gram);return(a.codePointAt(0)*65599+b.codePointAt(0))%buckets};
// Pieces of the criteria index (search/criteria_slices.py) for showing direct matches before the full index arrives.
// Both sizes must equal the Python ones. Past SLICE_BLOCKS files the full index is the cheaper download.
const SLICE_BUCKETS=1024,SLICE_CRITERIA=8,SLICE_BLOCKS=160;
const sliceBucket=text=>gramBucket(text.length>1?text:text+' ',SLICE_BUCKETS);
function slicePairs(term){
  const chars=Array.from(term);
  return [...new Set(chars.slice(1).map((char,index)=>chars[index]+char))];
}
// Positions of every criterion that can match a term, the code it spells, or the brand. load(path) resolves a parsed
// file. Null when only the full index can answer.
const inEvery=lists=>!lists.length?[]:lists.reduce((found,list)=>{const keep=new Set(list);return found.filter(position=>keep.has(position))});
async function slicePosted(name,text,load){
  const gaps=(await load(`pairs/${sliceBucket(text)}.json`))[name];
  let position=-1;
  return own(gaps,text)?gaps[text].map(gap=>position+=gap):[];
}
const sliceHolding=async(term,load)=>(await Promise.all([...new Set([term,...spellings(term)])].map(async name=>
  inEvery(await Promise.all(slicePairs(name).map(pair=>slicePosted('pairs',pair,load))))))).flat();
// Every criterion whose title, or the cancer it is filed under, can hold all the words.
const titleHolding=(words,load)=>Promise.all(words.map(async word=>own(cancerFiled,word)
  ?(await Promise.all([word,cancerFiled[word]].map(name=>sliceHolding(name,load)))).flat():sliceHolding(word,load))).then(inEvery);
async function slicePositions(terms,brand,load){
  if(!terms.length||terms.some(term=>Array.from(term).length<2))return null;
  if(brand||terms.length>1){
    // A name typed for an ingredient. What the ingredient is in, when only texts write it: the build has read its small files.
    const {drugs={}}=await load('drugs.json').catch(()=>({}));
    if(own(drugs,terms[0])){
      let position=-1;
      const known=drugs[terms[0]].map(gap=>position+=gap),typed=[...terms.slice(1),...Array.from(brand).length>1?[brand]:[]];
      return [...new Set([known,...await Promise.all(typed.flatMap(term=>[...new Set([term,squeezed(term)])]).map(term=>sliceHolding(term,load)))].flat())].sort((a,b)=>a-b);
    }
  }
  const holding=term=>sliceHolding(term,load);
  const wanted=terms.flatMap(term=>{
    const compact=squeezed(term);
    return compact===term?[holding(term)]:[holding(term),holding(compact)];
  });
  const code=codeKey(terms[0])||terms[0];
  wanted.push(slicePosted('codes',code,load));
  if(brand&&Array.from(brand).length>1)wanted.push(holding(brand));
  // Criteria whose title holds every word, however far apart.
  const typed=typedWords(terms[0]),words=typed.filter(word=>word.length>1);
  if(typed.length>1&&words.length)wanted.push(titleHolding(words,load));
  return [...new Set((await Promise.all(wanted)).flat())].sort((a,b)=>a-b);
}
async function criterionSlices(terms,brand,load,plain=null){
  // The criteria of a product lead by their titles, and the file of titles finds them without the small files of the ingredient.
  if(plain?.brand&&terms.length){
    const titled=await titledPositions(await brandPositions(terms[0],plain.brand,plain.day,load),terms[0],plain,load);
    if(titled?.[0]?.[0].stands)return sliceRecords(titled.slice(0,HEAD_ROWS).map(([row])=>row.position).sort((a,b)=>a-b),load);
  }
  const positions=await slicePositions(terms,brand,load);
  const leading=positions&&plain&&!brand&&new Set(positions.map(position=>Math.floor(position/SLICE_CRITERIA))).size>HEAD_BLOCKS
    ?await leadingPositions(positions,terms[0],plain,load):null;
  return positions&&sliceRecords(leading||positions,load);
}
// A broad word such as 유방암 is in over a hundred files. Titles, other names and dates of all criteria are in one file, and
// they alone decide the first rows unless few titles in force say the word. Null when the texts have to decide.
const HEAD_BLOCKS=12,HEAD_ROWS=10;
async function leadingPositions(positions,phrase,plain,load){
  const titled=await titledPositions(positions,phrase,plain,load);
  return !titled||titled.filter(([row])=>row.stands).length<3?null:titled.slice(0,HEAD_ROWS).map(([row])=>row.position).sort((a,b)=>a-b);
}
// The edition of a criterion on the day of the file, without its text.
function headRow({classes,heads},position,day){
  const [title,aliases,path,start,end,order]=heads[position],class_header=classes[path];
  return {...searchableCriterion({key:String(order).padStart(6,'0'),title,aliases,class_header,body:'',sequence:'',effective_date:String(start||''),
    class_no:class_header.match(/^\[(\d+)\]/)?.[1],series:class_header.split(' › ')[1]==='주요 암종별 항암요법'?'hira_onc':''}),
  position,stands:Boolean(start)&&end!==0&&String(start)<=day&&(end===null||day<String(end))};
}
// heads.json as it would be on another day.
const dayHeads=new WeakMap();
async function headsOn(day,load){
  const today=await load('heads.json');
  if(!day||today.day===day)return today;
  const past=await load('past.json').catch(()=>null);
  if(!past)return today;
  const kept=dayHeads.get(past);
  if(kept?.day===day)return kept;
  const file={day,classes:past.classes,heads:past.heads.map((spans,position)=>{
    let named,span;
    for(const next of spans){
      if(String(next[0])>day)break;
      span=next;
      if(next.length>3)named=next.slice(3);
    }
    return [...named,span[1],span[2],today.heads[position][5]];
  })};
  dayHeads.set(past,file);
  return file;
}
async function titledPositions(positions,phrase,{typed='',day,brand=null},load){
  // The file holds the editions of one day, and no text that names a code.
  if(codeKey(phrase))return null;
  const file=await headsOn(day,load);
  if(file.day!==day)return null;
  const rows=positions.map(position=>headRow(file,position,day)),rowsOf=new Map(rows.map(row=>[row.key,[row]]));
  return rankPublished(rows,phrase,{codes:[],relations:[],semantic:[]},key=>rowsOf.get(key),{brand,assignments:new Map(),
    qualifies:()=>true,code:codeKey(phrase),state:row=>row.stands?'시행 중':'종료',typed}).filter(({matchType})=>matchType!=='검색 문구 일치');
}
const brandPositions=async(ingredient,[name],day,load)=>(await headsOn(day,load)).heads.flatMap(([title],position)=>
  phraseIn(normalizeSearchText(title),ingredient)||titleNamesBrand(title,name)?[position]:[]);
// The titles that lead, best first, before any text has arrived. Empty while a text can still decide the first row: a title
// in force stands before every text, and what the finder ranks stands alone when no criterion holds the words.
async function firstTitles(terms,query,plain,load){
  const [phrase]=terms,{brand,day}=plain;
  if(!phrase)return [];
  const file=await headsOn(day,load);
  const [positions,scored]=brand?[await brandPositions(phrase,brand,day,load)]
    :await Promise.all([slicePositions(terms,'',load),finderScores(query,load)]);
  const titled=positions&&await titledPositions(positions,phrase,plain,load);
  if(!titled)return [];
  const ended=position=>Number(!headRow(file,position,day).stands);
  const first=titled.length?titled[0][0].stands?titled.slice(0,HEAD_ROWS).map(([row])=>row.position):[]
    // What the finder ranks is ranked by the titles of the day the page opens on.
    :positions.length||brand||file!==await load('heads.json')?[]:[...new Set([...wholeTitles(file,scored,phrase).filter(row=>row.stands).map(row=>row.position),
      ...finderRanked(scored).sort((a,b)=>ended(a)-ended(b))])].slice(0,HEAD_ROWS);
  return Object.assign(first.map(position=>[file.heads[position][0],position]),{similar:!titled.length});
}
async function sliceRecords(positions,load){
  const numbers=[...new Set(positions.map(position=>Math.floor(position/SLICE_CRITERIA)))];
  if(numbers.length>SLICE_BLOCKS)return null;
  const [scope,...blocks]=await Promise.all([load('scope.json'),...numbers.map(number=>load(`blocks/${number}.json`))]);
  const files=new Map(numbers.map((number,index)=>[number,blocks[index].criteria]));
  const found=positions.map(position=>files.get(Math.floor(position/SLICE_CRITERIA))[position%SLICE_CRITERIA]);
  const entries=found.flatMap(([editions])=>editions).sort((a,b)=>a[0]-b[0]);
  return {raw:entries.map(entry=>entry[2]),view:{...scope.coverage,benefit_members:found.flatMap(([,members])=>members),
    response_feed_runs:entries.map(([,feed])=>[feed,1])}};
}
// Finds criteria from any wording: every pair of letters counts by how rare it is among the criteria. The build weighs
// them (search/finder.py), so that a few small files rank everything. The constants must equal the Python ones.
const FINDER_LIMIT=10,FINDER_UNKNOWN=153;
const finderPlain=text=>String(text).normalize('NFKC').toLowerCase();
const finderJoined=text=>finderPlain(text).replace(/[^0-9a-z가-힣]/g,'');
function finderPieces(text){
  const found=new Set();
  for(const [token] of finderPlain(text).matchAll(/[0-9]+|[a-z]+|[가-힣]+/g)){
    if(!/[가-힣]/.test(token))found.add('='+token);
    else if(token.length===1)found.add('^'+token);
    else for(let i=0;i+1<token.length;i++)found.add(token.slice(i,i+2));
  }
  return found;
}
const finderBucket=piece=>gramBucket(piece.length<3?piece.padEnd(2):piece[1]+piece.at(-1),SLICE_BUCKETS);
async function finderScores(query,load){
  const word=finderJoined(query);
  if(!word)return {first:[],scores:new Map(),asked:0};
  const file=text=>load(`find/${finderBucket(text)}.json`);
  const pieces=[...finderPieces(query)];
  const [first,...posted]=await Promise.all([file(word).then(({answers})=>own(answers,word)?answers[word]:[]),
    ...pieces.map(piece=>file(piece).then(({pieces})=>own(pieces,piece)?pieces[piece]:[[],[]]))]);
  const scores=new Map();
  let asked=0;
  for(const [gaps,values] of posted){
    let position=-1;
    asked+=values.length?Math.max(...values):FINDER_UNKNOWN;
    gaps.forEach((gap,index)=>{position+=gap;scores.set(position,(scores.get(position)||0)+values[index])});
  }
  return {first,scores,asked};
}
// Positions of the criteria, best first. Under a filter only the criteria that pass it are ranked.
function finderRanked({first,scores,asked},passes=()=>true){
  const passing=[...scores].filter(([position])=>passes(position));
  // Below half of the best score the criteria only share common letters with the query.
  // When the best holds less than a quarter of the query, nothing answers it.
  let best=0;
  for(const [,score] of passing)if(score>best)best=score;
  const ranked=passing.filter(([,score])=>2*score>=best&&4*best>=asked).sort((a,b)=>b[1]-a[1]||a[0]-b[0]).map(([position])=>position);
  return [...new Set([...first.filter(passes),...ranked])].slice(0,FINDER_LIMIT);
}
// The keys of the criteria found, best first, and their editions.
// What was typed besides the filters.
function finderPhrase(text){
  const parsed=parseQuery(text);
  return Object.keys(parsed.filters).length&&parsed.literal?parseQuery(parsed.literal).query:parsed.query;
}
// Beside them, the criteria whose title holds every typed word (phrase) on the day of heads.json: they lead.
const TITLED_LIMIT=5,TITLED_SCORED=100;
const titledRows=new WeakMap();
function wholeTitles(file,{scores},phrase){
  // The titles and the cards ask the same thing.
  const known=titledRows.get(file);
  if(known?.phrase===phrase)return known.rows;
  const first=[...scores].sort((a,b)=>b[1]-a[1]||a[0]-b[0]).slice(0,TITLED_SCORED).map(([position])=>headRow(file,position,file.day));
  const rows=(titleCandidates(null,phrase,{codes:[],relations:[]},first,row=>row.stands?'시행 중':'종료').titles||[]).slice(0,TITLED_LIMIT);
  titledRows.set(file,{phrase,rows});
  return rows;
}
async function foundSlices(query,load,phrase=''){
  const block=position=>load(`blocks/${Math.floor(position/SLICE_CRITERIA)}.json`);
  const heads=load('heads.json').catch(()=>null),scored=await finderScores(query,load),positions=finderRanked(scored);
  // The texts are asked for at once: heads.json is large and arrives later.
  for(const position of positions)block(position).catch(()=>{});
  const file=await heads;
  if(!positions.length)return {keys:[],raw:[],scored};
  const words=file?.words,titled=words&&phrase?wholeTitles(file,scored,phrase).map(row=>row.position):[];
  const found=await sliceRecords([...new Set([...positions,...titled])].sort((a,b)=>a-b),load);
  const keys=await Promise.all(positions.map(async position=>
    (await block(position)).criteria[position%SLICE_CRITERIA][0][0][2].key));
  return {...found,keys,scored,words,places:new Map(keys.map((key,index)=>[key,positions[index]]))};
}
// A block holding a term holds every fragment of it, so the blocks listed under all of the term's fragments
// are a complete candidate set. load(path) resolves a parsed file under mfds/. Null when a term has no
// indexed fragment (e.g. 'l-'), so only the full index can answer it.
function candidateBlocks(terms,load){
  const fragments=terms.map(gramsOf);
  if(fragments.some(grams=>!grams.length))return null;
  return Promise.all(fragments.map(async grams=>{
    const lists=await Promise.all(grams.map(gram=>load(`grams/${gramBucket(gram)}.json`).then(file=>file.grams[gram]||[])));
    return lists.reduce((found,list)=>{const keep=new Set(list);return found.filter(id=>keep.has(id))});
  })).then(perTerm=>[...new Set(perTerm.flat())].sort((a,b)=>a-b));
}
// Joins blocks into the full index's shape, in global row order, so ranking ties break as in the full index.
function mergeBlocks(blocks){
  const dictFields=['entp_name','main_item_ingr','main_item_ingr_eng','permit_date','withdrawn'];
  const rows=[];
  for(const block of blocks)for(let i=0;i<block.row.length;i++)rows.push([block.row[i],block,i]);
  rows.sort((a,b)=>a[0]-b[0]);
  const index={dicts:{},item_seq:[],item_name:[],revision_count:[],content_group:[],detail_version:[]},ids={};
  for(const field of dictFields){index.dicts[field]=[];index[field]=[];ids[field]=new Map()}
  for(const[,block,i]of rows){
    for(const field of['item_seq','item_name','revision_count','content_group','detail_version'])index[field].push(block[field][i]);
    for(const field of dictFields){
      const value=block[field][i];let id=ids[field].get(value);
      if(id===undefined){id=index.dicts[field].length;ids[field].set(value,id);index.dicts[field].push(value)}
      index[field].push(id);
    }
  }
  return index;
}
// {index, matches} for terms of at least MIN_PRODUCT_TERM characters. fullIndex() resolves the built full index.
async function productResults(terms,load,fullIndex){
  const candidates=candidateBlocks(terms,load),ids=candidates&&await candidates;
  const index=!ids||ids.length>FULL_INDEX_BLOCKS?await fullIndex():buildMfdsIndex(mergeBlocks(await Promise.all(ids.map(id=>load(`blocks/${id}.json`)))));
  return {index,matches:matchMfds(index,terms)};
}
// The group's shown product: best tier, then a marketed one, then the bucket's order (oldest permit first).
// withdrawn counts the other products that are no longer marketed.
function groupRepresentative(index,bucket){
  const off=match=>index.withdrawn.table[index.withdrawn.ids[match[1]]]?1:0;
  let best=bucket[0],withdrawn=0;
  for(const match of bucket)if(match[0]<best[0]||(match[0]===best[0]&&off(match)<off(best)))best=match;
  for(const match of bucket)if(match!==best)withdrawn+=off(match);
  return {best,withdrawn};
}
const compact=text=>String(text).replace(/[\s·ㆍ]/g,'');
// '포시가정10밀리그램(다파글리플로진프로판디올수화물)' -> '포시가정10밀리그램' when the parentheses repeat an ingredient
// shown in the group heading; other notes such as '(수출용)' stay.
function shortProductName(name,ingredientRaw){
  const match=/^(.*\S)\s*\(([^()]*)\)$/.exec(name);
  if(!match)return name;
  const inside=compact(match[2]);
  return ingredientParts(ingredientRaw).some(part=>{const head=compact(part).slice(0,3);return head.length===3&&inside.includes(head)})?match[1]:name;
}
// Puts '1. … 2. … 3. …' items of one paragraph on their own lines. Only the next number in sequence starts a
// line, so a reference such as '11. 전문가를 위한 정보' inside item 1 stays in place.
function numberedLines(text){
  let next=1;
  return String(text).replace(/(^|\s+)(\d{1,2})\.\s/g,(all,space,number)=>{
    if(Number(number)!==next)return all;
    next++;
    return(next===2&&!space?'':'\n')+number+'. ';
  }).replace(/^\n/,'');
}
const TARGET_SHARD=/^[a-z0-9]{9}$/;
const targetShard=code=>TARGET_SHARD.test(code)?code.slice(0,3):'';
function targetMatches(index,shards,phrase){
  if(!index)return [];
  const code=codeKey(phrase),prefix=code&&targetShard(code),found=[];
  if(code&&prefix){
    for(const [scheme,,id] of shards?.[prefix]?.[code]||[])found.push([id,`${scheme} 일치: ${code.toUpperCase()}`]);
  }else{
    for(const id of index.names?.[compactName(phrase)]||[])found.push([id,'이름 일치']);
  }
  const seen=new Set(),results=[];
  for(const [id,reason] of found){
    if(seen.has(id)||!index.targets?.[id])continue;
    seen.add(id);
    const [path,label,level]=index.targets[id];
    results.push({id,path,label,level,reason});
  }
  return results;
}
const response=(typeof createSearchResponse==='function'?createSearchResponse:require('./search-response.js'))({compareValues});
return {...response,headsOn,codedNames,solidCancer,spacedIn,proseAt,proseIn,everydayNames,officialPhrase,askedName,knownStem,contentWords,titleCandidates,textCandidates,nearCandidates,closestWords,searchWords,offeredWords,finderScores,finderRanked,finderPhrase,foundSlices,firstTitles,criterionSlices,namedInForce,chapterNames,besideCancer,withIngredients,cancerPart,typedName,writesName,slicePairs,sliceBucket,SLICE_BUCKETS,SLICE_CRITERIA,benefitCandidates,compareValues,compareKeys,codeKey,parseQuery,removeQueryFilters,documentMayMatch,rankPublished,targetShard,targetMatches,queryShape,productQuery,productDoseMatches,incompleteCombinationDose,productNameMatches,productForm,permitLabel,permitDose,permitSearchTerm,strengthPermits,compactName,hiraProductRoute,hiraNameRoute,soundKey,hiraProductGroups,productQueryKey,nameKey,procedureName,criteriaPhrase,brandQuery,titleNamesBrand,phraseIn,textAt,textIn,productsFirst,checkedProducts,hiraProductResults,MATCH_TIERS,TIER_LABELS,TITLE_WORDS,TEXT_WORDS,SIMILAR_NOTE,LOOKUP_LIMIT,lookupWords,checkedLookup,checkedResponseOrigins,responseFeedOrigins,validFeedRuns,criterionCodePostings,lookupCandidates,aliasScores,termScores,exactTitleOrAlias,productBase,productBaseLabel,baseProductRows,groupRepresentative,shortProductName,numberedLines,MFDS_DETAIL_URL,GRAM_BUCKETS,searchTerms,NOTICE_TERM,FULL_INDEX_BLOCKS,MIN_PRODUCT_TERM,productTerms,gramsOf,gramBucket,candidateBlocks,mergeBlocks,productResults,MFDS_GROUP_LIMIT,CRITERIA_LIMIT,TRUNCATED,dateLabel,criterionNoticeHeading,baseName,brandName,searchableCriterion,distinctClassHeader,byNewest,groupsBy,groupCriteria,buildMfdsIndex,matchMfds,materializeMfds,ingredientParts,ingredientLabel,indicationGroups};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=SearchCore;
