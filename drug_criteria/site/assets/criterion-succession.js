(()=>{
  const note=document.getElementById('criterion-date-status');
  const links=[...document.querySelectorAll('[data-succession]')];
  let last;
  coverageDate.onChange(value=>{
    const repeated=value===last;
    last=value;
    if(!/^\d{8}$/.test(value||''))return;
    const states=[...document.querySelectorAll('[data-criterion-edition] [data-coverage-state]')];
    if(states.some(state=>state.dataset.active==='true'))return;
    for(const link of links){
      const {relation,effective,status}=link.dataset;
      if(relation==='successor'?effective<=value:value<effective){
        note.textContent=status;
        note.hidden=false;
        // The text below did not apply yet: it says so and waits closed behind the link to the earlier criterion.
        if(relation==='predecessor')for(const state of states)if(state.dataset.start>value){
          state.textContent='시행 전';
          // Once for a date: a text the reader then opens stays open.
          if(!repeated)state.closest('[data-criterion-edition]').open=false;
        }
      }
    }
  });
})();
