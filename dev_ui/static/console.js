const $ = id => document.getElementById(id);
const node = (tag, text, className = '') => Object.assign(document.createElement(tag), {textContent:text, className});
const states = {running:'运行中',succeeded:'已完成',failed:'失败',cancelled:'已取消'};
const active = job => job?.state === 'running';
const duration = job => Number(job.elapsed || 0).toFixed(1) + ' s';
const date = t => t ? new Date(t*1000).toLocaleString('zh-CN',{hour12:false}) : '';
const MB = bytes => (bytes/1048576).toFixed(2) + ' MB';
const size = bytes => bytes < 1024 ? bytes + ' B' : bytes < 1048576 ? (bytes/1024).toFixed(1) + ' KB' : MB(bytes);
const PAGE = 1024;

export function createConsole({api, toast, openResult, edit, rerun, refresh, onJob, titles}) {
  const history = $('history-list'), terminal = $('log-rows'), follow = $('log-follow');
  const title = job => titles[job.command_id] || job.command_id;
  let jobs = [], selected, page, timer, version = 0, stopping, offline = false;

  function renderHistory() {
    $('history-count').textContent = jobs.length;
    $('latest-task').disabled = !jobs.length;
    history.replaceChildren();
    if (!jobs.length) history.append(node('p','还没有运行过任务。'));
    for (const job of jobs) {
      const btn = node('button','');
      const badge = node('span',states[job.state],'task-state');
      badge.dataset.state = job.state;
      btn.title = job.id + ' · ' + date(job.started);
      btn.append(node('code','#'+job.id.slice(4)),node('strong',title(job)),
        node('span',date(job.started),'task-date'),node('time',duration(job)),badge);
      btn.onclick = () => select(job.id);
      btn.setAttribute('aria-current',job.id === selected);
      history.append(btn);
    }
  }

  function current() { return jobs.find(j => j.id === selected); }

  function renderResult() {
    const job = current();
    $('task-tools').hidden = !job;
    $('log-label').textContent = job?.id || '';
    $('stop-task').hidden = !active(job);
    $('stop-task').disabled = stopping === selected;
    $('stop-task').textContent = stopping && stopping === selected ? '正在停止…' : '停止任务';
    if (!job) return;
    $('task-remove').disabled = active(job);
    $('task-rerun').disabled = active(jobs[0]);
    $('task-error').hidden = !job.error;
    $('task-error').textContent = job.error || '';
    const receipt = job.receipt || {};
    const result = $('task-info');
    result.querySelector('summary').textContent = '运行参数与回执' +
      (receipt.tests != null ? ' · ' + receipt.tests + ' 项测试 · ' + receipt.status : '');
    if (receipt.selection?.attempts) {
      const selected = receipt.selection.selected || '没有完整批次';
      result.querySelector('summary').textContent += ' · 尝试 ' +
        receipt.selection.attempts.length + ' 张地图 · ' + selected;
    }
    result.querySelector('pre').textContent = job.command + '\n\n' +
      JSON.stringify({params:job.params,returncode:job.returncode,receipt},null,2);
    const open = $('task-open');
    open.hidden = true;
    if (active(job)) return;
    const jump = (label, view, id) => {
      open.hidden = false;
      open.textContent = label;
      open.onclick = () => openResult(view,id,job);
    };
    if (job.command_id === 'capture' && job.state === 'succeeded') {
      jump('在实机采集中查看','episode');
    } else if (job.command_id === 'world_gen' && job.state === 'succeeded') {
      jump('为此地图配置路线','map');
    } else if (job.run_id) jump('在实验分析中打开','run',job.run_id);
    else if (job.batch_id) jump('在路线检查中打开','batch',job.batch_id);
  }

  function select(id) {
    selected = id;
    [...history.children].forEach((button,i) => button.setAttribute('aria-current',jobs[i]?.id === id));
    $('task-info').open = false;
    renderResult();
    openPage(0,true);
  }

  function matches(row) {
    const channel = $('log-source').value;
    return (!channel || channel === row.stream) &&
      row.text.toLowerCase().includes($('log-search').value.toLowerCase());
  }

  function renderLines(append = null) {
    if (!page) return;
    if (!append) terminal.replaceChildren();
    terminal.querySelector('.log-empty')?.remove();
    for (const row of (append || page.rows)) {
      if (!matches(row)) continue;
      const line = node('p','',row.stream);
      line.append(node('small',row.t.toFixed(2)+'s'),node('span',row.text));
      line.title = row.stream === 'err' ? 'stderr' : 'stdout';
      terminal.append(line);
    }
    if (!terminal.childElementCount) {
      const message = page.rows.length ? '本页没有匹配的日志' :
        !selected ? '运行命令后，输出将显示在这里' : page.done ? '此任务没有日志' : '等待任务输出…';
      terminal.append(node('p',message,'log-empty'));
    }
    $('log-pages').hidden = !page.start && !page.more;
    $('log-range').textContent = '第 ' + (page.start+1) + '–' + (page.start+page.rows.length) + ' 行';
    $('log-older').disabled = !page.start;
    $('log-newer').disabled = !page.more;
    $('copy-log').disabled = !selected || !page.rows.length;
    if (follow.checked) terminal.scrollTop = terminal.scrollHeight;
  }

  function openPage(start, auto) {
    page = {start,rows:[],done:false,more:false,busy:false};
    follow.checked = auto;
    terminal.scrollTop = 0;
    renderLines();
    readLog().catch(e => toast(e.message));
  }

  async function readLog() {
    const target = page;
    if (!selected || !target || target.busy || target.done) return;
    target.busy = true;
    try {
      // Only keep one page alive. Older pages are always available from disk.
      while (page === target) {
        const running = active(current());
        const after = target.start + target.rows.length;
        const {lines,more} = await api('jobs/logs',{id:selected,after});
        if (page !== target) return;
        const batch = lines.slice(0,PAGE-target.rows.length);
        target.rows.push(...batch);
        target.more = more || lines.length > batch.length;
        target.done = !running && !target.more;
        if (batch.length || !target.rows.length || target.more) renderLines(batch);
        if (!target.more) break;
        if (target.rows.length === PAGE) {
          if (follow.checked && running) openPage(after+batch.length,true);
          else target.done = true;
          break;
        }
      }
    } finally { target.busy = false; }
  }

  terminal.onscroll = () => {
    const bottom = terminal.scrollHeight-terminal.scrollTop-terminal.clientHeight < 6;
    if (bottom && !follow.checked && page.more && active(current())) {
      openPage(page.start+page.rows.length,true);
    } else follow.checked = bottom;
  };
  follow.onchange = () => {
    if (follow.checked) {
      terminal.scrollTop = terminal.scrollHeight;
      if (page.more) openPage(page.start+page.rows.length,true);
    }
  };
  $('log-source').onchange = $('log-search').oninput = () => renderLines();
  $('log-older').onclick = () => openPage(Math.max(0,page.start-PAGE),false);
  $('log-newer').onclick = () => openPage(page.start+page.rows.length,false);
  $('copy-log').onclick = async () => {
    const id = selected;
    let after = 0, text = '';
    try {
      do {
        const result = await api('jobs/logs',{id,after});
        if (id !== selected) return;
        for (const line of result.lines) {
          if (matches(line)) text += '[' + line.stream + '] ' + line.text + '\n';
          after = line.seq;
        }
        if (text.length > 8*1024*1024) throw new Error('匹配日志超过复制上限，请缩小关键字范围。');
        if (!result.more) break;
      } while (true);
      if (!text) return toast('没有匹配的日志');
      await navigator.clipboard.writeText(text);
      toast('已复制匹配的日志');
    } catch (e) { toast(e.message); }
  };

  function update(job, rows, latest = false) {
    const old = jobs[0];
    if (!active(job)) stopping = null;
    if (rows) {
      jobs = rows;
      renderHistory();
      if (latest || !current()) {
        select(jobs[0]?.id);
        history.scrollTop = 0;
      } else renderResult();
    } else if (active(job)) {
      jobs[0] = job;
      history.querySelector('time').textContent = duration(job);
    }
    onJob(job);
    if (old && !active(job) && (active(old) || old.id !== job.id)) {
      Promise.resolve(refresh()).catch(e => toast(e.message));
      refreshSize();
    }
  }

  async function poll(force = false, latest = false) {
    const ticket = ++version;
    clearTimeout(timer);
    try {
      let job = await api('job');
      const changed = job.id !== (jobs[0]?.id ?? null) || job.state !== (jobs[0]?.state || 'idle')
        || job.started !== (jobs[0]?.started ?? 0);
      const rows = force || changed ? await api('jobs') : null;
      if (ticket !== version) return;
      if (rows) job = rows[0] || {id:null,state:'idle'};
      update(job,rows,latest);
      offline = false;
      await readLog();
    } catch (e) {
      if (!offline && ticket === version) toast(e.message);
      offline = true;
    } finally {
      if (ticket === version) timer = setTimeout(poll, !offline && active(jobs[0]) ? 300 : 3000);
    }
  }

  function watch(job) {
    update(job,[job,...jobs.filter(j => j.id !== job.id)],true);
    return poll();
  }
  function focus() {
    history.scrollTop = 0;
    select(jobs[0]?.id);
    $('task-panel').scrollIntoView({block:'nearest'});
  }
  $('reload-tasks').onclick = () => poll(true);
  $('latest-task').onclick = focus;
  $('stop-task').onclick = async () => {
    stopping = selected;
    renderResult();
    try { await api('jobs/cancel',{id:selected},true); }
    catch (e) { stopping = null; toast(e.message); renderResult(); }
    await poll();
  };
  $('task-edit').onclick = () => edit(current());
  $('task-rerun').onclick = () => rerun(current());
  $('task-remove').onclick = () => showCache(selected);

  const groups = {jobs:'任务历史与日志',staging_runs:'UI 生成暂存目录',eval_runs:'UI 评测输出目录'};
  const dialog = $('cache-dialog'), list = $('cache-groups'), notice = $('cache-notice');
  const linked = $('include-outputs'), remove = $('cache-delete');
  let cacheTicket = 0, confirming = false, deleting = false;
  async function refreshSize() {
    try { $('cache-size').textContent = MB((await api('cache')).total_bytes); }
    catch { $('cache-size').textContent = '—'; }
  }

  function changeSelection() {
    const checked = [...list.querySelectorAll('input:checked')];
    linked.disabled = !checked.some(el => el.name === 'jobs');
    if (linked.disabled) linked.checked = false;
    const total = checked.reduce((n,el) => n+Number(el.dataset.bytes),0);
    $('cache-picked').textContent = '已选 ' + checked.length + ' 项 · ' + size(total);
    remove.disabled = deleting || !checked.length;
    remove.textContent = '删除所选';
    notice.textContent = '';
    confirming = false;
  }
  function drawCache(cache, preselect) {
    list.replaceChildren();
    $('cache-total').textContent = $('cache-size').textContent = MB(cache.total_bytes);
    for (const [key,label] of Object.entries(groups)) {
      const rows = cache[key];
      if (key === 'jobs') rows.reverse();
      const heading = node('h3',label + ' · ' + rows.length);
      heading.append(node('span',size(rows.reduce((n,r) => n+r.bytes,0))));
      list.append(heading);
      for (const row of rows) {
        const line = document.createElement('label');
        const input = Object.assign(document.createElement('input'),{type:'checkbox',name:key,value:row.id,
          disabled:row.protected,checked:!row.protected && key === 'jobs' && row.id === preselect});
        input.dataset.bytes = row.bytes;
        input.dataset.failed = ['failed','cancelled'].includes(row.state) || row.status === 'incomplete' ||
          key === 'eval_runs' && (!row.ending || row.ending === 'error' || row.success === false);
        const text = node('span',row.id + (row.protected ? ' · 运行中，已保护' : ''));
        const details = key === 'jobs' ? [title(row),states[row.state]] :
          key === 'eval_runs' ? [row.episode_id,row.model,row.ending,
            row.scored ? row.success ? '成功' : '失败' : '未计分'] :
          [row.map_names.join('、'),{ready:'已完成',routes:'仅路线',world:'仅地图',incomplete:'未完成'}[row.status]];
        text.append(node('small',[...details,date(row.started || row.mtime)].filter(Boolean).join(' · ')));
        line.append(input,text,node('code',size(row.bytes)));
        list.append(line);
      }
    }
    changeSelection();
  }
  async function showCache(preselect) {
    const ticket = ++cacheTicket;
    linked.checked = false;
    list.replaceChildren(node('p','正在统计本地缓存…'));
    changeSelection();
    dialog.showModal();
    dialog.scrollTop = 0;
    try {
      const cache = await api('cache');
      if (ticket !== cacheTicket || !dialog.open) return;
      drawCache(cache, preselect);
      list.querySelector('input:checked')?.scrollIntoView({block:'center'});
    } catch (e) { list.replaceChildren(); notice.textContent = e.message; }
  }
  list.onchange = linked.onchange = changeSelection;
  for (const button of dialog.querySelectorAll('[data-pick]')) {
    button.onclick = () => {
      const mode = button.dataset.pick;
      for (const el of list.querySelectorAll('input:not(:disabled)')) {
        el.checked = mode === 'all' || (mode === 'failed' && el.dataset.failed === 'true');
      }
      changeSelection();
    };
  }
  $('cache-back').onclick = $('cache-close').onclick = () => dialog.close();
  remove.onclick = async () => {
    if (deleting) return;
    if (!confirming) {
      notice.textContent = '删除后无法恢复。' + (linked.checked ? '同时删除关联的 UI 产出，可能包含同一目录后续生成的其他批次。' : '');
      remove.textContent = '确认删除';
      confirming = true;
      dialog.scrollTop = dialog.scrollHeight;
      return;
    }
    const payload = {include_outputs:linked.checked};
    for (const el of list.querySelectorAll('input:checked')) (payload[el.name] ??= []).push(el.value);
    deleting = remove.disabled = true;
    try {
      const cache = await api('cache/delete',payload,true);
      $('cache-size').textContent = MB(cache.total_bytes);
      dialog.close();
      toast('已删除所选缓存');
      await poll(true);
      await refresh();
    } catch (e) {
      if (dialog.open) notice.textContent = e.message;
      else toast(e.message);
    } finally {
      deleting = remove.disabled = confirming = false;
      remove.textContent = '删除所选';
    }
  };
  return {watch, focus, showCache, refresh:() => { refreshSize(); return poll(true); }};
}
