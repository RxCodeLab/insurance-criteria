// Asks for the small files of the query in the address while the rest of the page is still arriving. A file asked for
// here and not needed costs nothing else: search-ui/criteria-slices.js decides what is read and shown.
globalThis.earlyFiles=new Map();
(()=>{
  const pin=document.querySelector('meta[name="search-slices"]'),query=new URLSearchParams(location.search).get('q')?.normalize('NFKC').toLowerCase().trim();
  if(!pin||!query||query.length>60)return;
  const fetchEarly=url=>{
    if(earlyFiles.has(url))return;
    const answer=fetch(url);
    answer.catch(()=>{});
    earlyFiles.set(url,answer);
  };
  const ask=path=>fetchEarly(`${pin.content}${path}.json?v=${pin.dataset.build}`);
  // The same numbers as gramBucket and finderBucket in search-core.js.
  const bucket=(a,b)=>(a.codePointAt(0)*65599+b.codePointAt(0))%1024;
  const pairs=(text,folder)=>{const letters=[...text];letters.slice(1).forEach((letter,index)=>ask(`${folder}/${bucket(letters[index],letter)}`))};
  const words=query.match(/[0-9]+|[a-z]+|[가-힣]+/g)||[],joined=words.join('');
  const products=document.querySelector('meta[name="search-products"]');
  if(products)fetchEarly(`${products.content}?v=${products.dataset.sha256}`);
  ask('scope');
  if(joined)ask('find/'+bucket(joined.length<3?joined[0]:joined[1],joined.length<2?' ':joined.at(-1)));
  for(const word of words)if(/[가-힣]/.test(word)&&word.length>1)pairs(word,'find');
  else{const piece=(/[가-힣]/.test(word)?'^':'=')+word;ask('find/'+bucket(piece.length<3?piece[0]:piece[1],piece.at(-1)))}
  pairs(query.replace(/\s+/g,' '),'pairs');
  pairs(query.replace(/\s+/g,''),'pairs');
  // One word is often in too many criteria to read them all.
  if(words.length===1)ask('heads');
})();
