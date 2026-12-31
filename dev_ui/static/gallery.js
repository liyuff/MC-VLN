// Read-only examples from the standalone Studio. Separate from dataset episodes.
const $=id=>document.getElementById(id);
const node=(tag,label)=>Object.assign(document.createElement(tag),{textContent:label});
const url=(id,kind)=>'/api/demo?'+new URLSearchParams({id,kind});
const clock=time=>Math.floor(time/60)+':'+String(Math.floor(time%60)).padStart(2,'0');

export function createGallery() {
  const panel=$('gallery'), video=$('demo-video'), transcript=$('demo-lines');
  let selected, active=-1;
  function clear() {
    panel.hidden=true;
    if (video.hasAttribute('src')) {
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    selected=null;
  }
  function sync(frame) {
    if (!selected) return;
    const i=selected.lines.findIndex(([start,end])=>frame>=start && frame<end);
    if (i<0 || i===active) return;
    transcript.children[active]?.removeAttribute('aria-current');
    active=i;
    const row=transcript.children[i];
    row.setAttribute('aria-current','true');
    const y=row.getBoundingClientRect().top-transcript.getBoundingClientRect().top;
    if (y<0 || y+row.offsetHeight>transcript.clientHeight) transcript.scrollTop+=y-10;
    $('demo-caption').textContent=selected.lines[i][3];
    $('demo-chinese').textContent=selected.lines[i][2];
  }
  function align() {
    if (selected) sync(Math.min(selected.frames-1,Math.floor(video.currentTime*20+.001)));
  }
  video.ontimeupdate=video.onseeked=align;
  video.onerror=()=>{
    if (selected && video.hasAttribute('src')) $('demo-failure').hidden=false;
  };
  function show(rows,id,choose) {
    const row=rows.find(r=>r.id===id)||rows[0];
    selected=row;
    active=-1;
    panel.hidden=false;
    video.pause();
    video.poster=url(row.id,'jpg');
    video.src=url(row.id,'mp4');
    $('demo-failure').hidden=true;
    $('demo-download').href=video.src;
    $('demo-download').download='MC-VLN-'+row.id+'.mp4';
    $('demo-title').textContent=row.title;
    $('demo-length').textContent=row.distance+' · '+row.frames+' 帧';
    $('demo-select').replaceChildren(...rows.map(r=>{
      const b=node('button',''), poster=document.createElement('img');
      poster.alt=''; poster.src=url(r.id,'jpg');
      b.setAttribute('aria-pressed',String(r===row));
      b.append(poster,node('span',r.category));
      b.onclick=()=>{if (r!==row) choose(r.id);};
      return b;
    }));
    transcript.replaceChildren(...row.lines.map(([begin,,zh,en])=>{
      const b=node('button',''), text=node('span',en);
      b.className='item';
      text.append(node('small',zh));
      b.append(node('time',clock(begin/20)),text);
      b.onclick=()=>{
        video.currentTime=begin/20;
        sync(begin);
      };
      return b;
    }));
    transcript.scrollTop=0;
    sync(0);
  }
  return {clear,show};
}
