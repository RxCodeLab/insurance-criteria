// Asks for the small files of the query in the address while the rest of the page is still arriving. A file asked for
// here and not needed costs nothing else: search-ui/criteria-slices.js decides what is read and shown.
globalThis.earlyFiles=new Map();
(()=>{
  const pin=document.querySelector('meta[name="search-slices"]'),query=new URLSearchParams(location.search).get('q')?.normalize('NFKC').toLowerCase().trim();
  if(!pin||!query||query.length>60)return;
  const fetchEarly=(url,options)=>{
    if(earlyFiles.has(url))return;
    const answer=fetch(url,options);
    answer.catch(()=>{});
    earlyFiles.set(url,answer);
  };
  const ask=(path,options)=>fetchEarly(`${pin.content}${path}.json?v=${pin.dataset.build}`,options);
  // The same numbers as gramBucket and finderBucket in search-core.js.
  const bucket=(a,b)=>(a.codePointAt(0)*65599+b.codePointAt(0))%1024;
  const pairs=(text,folder)=>{const letters=[...text];letters.slice(1).forEach((letter,index)=>ask(`${folder}/${bucket(letters[index],letter)}`))};
  const words=query.match(/[0-9]+|[a-z]+|[가-힣]+/g)||[],joined=words.join('');
  // One date beside other words sets the day and is no part of a name or a title (parseQuery in search-core.js).
  const clean=query.replace(/[‐-—−]/g,'-'),dated=/(?<!\S)([12][0-9]{3})(?:([-/.]?)([0-9]{2})\2([0-9]{2})|년\s+([0-9]{1,2})월\s+([0-9]{1,2})일)(?:[?!\s]+$|(?!\S))/g;
  const [[,year,,month,day,m=month,d=day]=[],another]=clean.matchAll(dated);
  const undated=!another&&new Date(year,m-1,d).getMonth()===m-1&&clean.replace(dated,' ').trim()||query;
  const sounds=[['^레베','레비'],['친$','틴'],['드로네이트$','드론산'],['(?:버|비어)$','비르'],['ᅵ움','ᅲᆷ'],['ᅡ이(?!ᆫ)','ᅵ'],
    ['ᅦ이(?![ᆨ-ᇂ])','ᅦ'],['[ᅢᅦ]','ᅡ'],['ᅲ','ᅮ'],['르(?=[^ᄅᆨ-ᇂ])|(?<!이)ᆯ(?=[ᄀ-ᄄᄆ-ᄊᄌ-ᄒ])',''],['ᆨ(?=ᄉ)',''],['[ᄌᄊ]','ᄉ']
  ].map(([pattern,sound])=>[new RegExp(pattern.normalize('NFD'),'g'),sound.normalize('NFD')]);
  const soundKey=name=>/^[가-힣]{3,}$/.test(name)?
    sounds.reduce((text,[pattern,sound])=>text.replace(pattern,sound),name.normalize('NFD')).normalize('NFC'):'';
  const products=document.querySelector('meta[name="search-products"]');
  if(products){
    const version='?v='+products.dataset.sha256;
    fetchEarly(products.content+version);
    // hiraNameRoute and soundKey in search-core.js: the files of names that the query, or its words beside a cancer, can be in.
    const file=key=>{
      const latin=/^[a-z]/.test(key),letters=latin?[...key].slice(0,4):[...key,'\0'].slice(0,2);
      fetchEarly(`search-products/names/${letters.reduce((bucket,letter)=>(bucket*65599+letter.codePointAt(0))%(latin?128:512),0)+(latin?512:0)}.json${version}`);
    };
    const parts=undated.split(/\s+/);
    for(const name of new Set([parts.join(''),.../암|종양|백혈병|림프종|골수종|흑색종|육종|세포종|중피종|기스트|[a-z]{3}/.test(undated)?parts.filter(part=>part.length>1&&!/암$/.test(part)):[]])){
      file(name);
      const sound=soundKey(name);
      if(sound)file('~'+sound);
    }
  }
  ask('scope');
  if(joined)ask('find/'+bucket(joined.length<3?joined[0]:joined[1],joined.length<2?' ':joined.at(-1)));
  for(const word of words)if(/[가-힣]/.test(word)&&word.length>1)pairs(word,'find');
  else{const piece=(/[가-힣]/.test(word)?'^':'=')+word;ask('find/'+bucket(piece.length<3?piece[0]:piece[1],piece.at(-1)))}
  // An everyday word is searched as its official term (everydayRule in search-core.js): the files of both.
  const spaced=undated.replace(/\s+/g,' '),names=JSON.parse(document.querySelector('meta[name="everyday-names"]')?.content||'{}');
  const plain=name=>name.toLowerCase().replace(/[ /-]/g,''),held=plain(spaced);
  const known=Object.keys(names).filter(name=>held.includes(plain(name))).sort((a,b)=>b.length-a.length).map(name=>[...plain(name)].join('[ /-]?'));
  const official=known.length?spaced.replace(new RegExp(`(?<![가-힣a-z0-9])(${known.join('|')})(?: ?(?:치료비|치료|환자|(약|치료약|치료제|주사|검사|촬영|수술|시술|이식|발치|요법|입원료)))?(?![가-힣a-z0-9])`,'g'),(match,word,ending='')=>{
    const name=names[Object.keys(names).find(name=>plain(name)===plain(word))].toLowerCase();
    return name.endsWith(ending)||/[수시]술/.test(ending)&&name.endsWith('술')?name:name+' '+ending;
  }):spaced;
  for(const phrase of new Set([spaced,official]))for(const text of new Set([phrase,phrase.replaceAll(' ','')]))pairs(text,'pairs');
  ask('heads');
  ask('drugs');
  // The titles of another day than the one the page opens on.
  if(new URLSearchParams(location.search).get('date')||/(?:^|\s)[12][0-9]{3}(?:[0-9]{4}|[-/.][0-9]{2}[-/.][0-9]{2}|년)(?:\s|$)/.test(query))ask('past');
  ask('pages',{priority:'low'});
})();
