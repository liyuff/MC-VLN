// Decision indexes, game ticks and captured frames use different time bases.
export function samplesFor(steps, decisions) {
  const indices=decisions.map(row=>row.index);
  const end=steps.length-1;
  if (indices.length && steps[end]?.image && end>indices.at(-1)) indices.push(end);
  return indices;
}

export function sampleAt(indices, tick) {
  // Never associate an observation with a future decision.
  const next=indices.findIndex(i=>i>tick);
  return next<0 ? Math.max(0,indices.length-1) : Math.max(0,next-1);
}

export function frameURL(kind,id,index,params={}) {
  return '/api/frame?'+new URLSearchParams({kind,id,index,...params});
}

export function reviewWindow(rows,position,memoryMode) {
  if (position<0 || !rows[position]) return [];
  return rows.slice(memoryMode==='decision4'?Math.max(0,position-4):position,position+1);
}

const tag=(type,text='')=>Object.assign(document.createElement(type),{textContent:text});

export function decisionReview({data,rows,position,instruction,select,show}) {
  const current=rows[position];
  if (!current) return;
  const panel=tag('div'), gallery=tag('section'), info=tag('section');
  panel.className='review';
  gallery.className='observations';
  const hero=tag('div'), thumbnails=tag('div'), caption=tag('strong');
  hero.className='observation-image';
  thumbnails.className='observation-strip';
  const memory=data.reference_source==='task' ? data.summary.memory_mode : null;
  const history=reviewWindow(rows,position,memory);
  function image(row) {
    const img=document.createElement('img');
    img.alt='决策 '+row.detail.step+' 的观察画面';
    img.onerror=()=>img.replaceWith(tag('span','此步缺图'));
    img.src=frameURL('run',data.id,row.index);
    return img;
  }
  function focus(row) {
    hero.replaceChildren(row.image?image(row):tag('span','此步未保存截图'));
    caption.textContent=(row===current?'当前观察':'此前观察')+' · 决策 '+row.detail.step+
      ' · 游戏步 '+row.index+(row===current?'':' · '+(row.detail.action || '未保存动作'));
    for (const b of thumbnails.children) b.setAttribute('aria-pressed',String(+b.dataset.step===row.detail.step));
  }
  if (history.length>1) {
    for (const row of history) {
      const b=tag('button');
      b.dataset.step=row.detail.step;
      b.append(row.image?image(row):tag('span','缺图'),tag('b',row===current?'当前 '+row.detail.step:'决策 '+row.detail.step));
      b.onclick=()=>focus(row);
      thumbnails.append(b);
    }
  }
  const actions=tag('div'), left=tag('button','上次决策'), right=tag('button','下次决策');
  left.disabled=position===0;
  right.disabled=position===rows.length-1;
  left.onclick=()=>select(position-1);
  right.onclick=()=>select(position+1);
  actions.className='review-actions';
  actions.append(left,tag('span',(position+1)+' / '+rows.length),right);
  info.append(tag('h3','模型动作'),tag('code',current.detail.action||'未保存动作'));
  const meta=[];
  if (current.detail.ticks!=null) meta.push('持续 '+current.detail.ticks+' tick');
  if (current.detail.elapsed_ms!=null) meta.push('耗时 '+(current.detail.elapsed_ms/1000).toFixed(2)+' 秒');
  if (current.detail.action_sim_step!=null) meta.push('动作起于游戏步 '+current.detail.action_sim_step);
  if (meta.length) info.append(tag('p',meta.join(' · ')));
  info.append(tag('h3','原始导航指令'),tag('p',instruction?.text || '未匹配到这局的指令。'));
  gallery.append(hero,caption,thumbnails,actions);
  focus(current);
  panel.append(gallery,info);
  show('决策 '+current.detail.step+' · 游戏步 '+current.index,panel);
}
