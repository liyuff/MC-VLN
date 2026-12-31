// Only the server maps these form values to CLI flags and executable paths.
export const presets = [
  {name:'快速主模块单测', command_id:'unittest', params:{target:'all_root',failfast:true}},
  {name:'新建中等难度样例', command_id:'difficulty', params:{
    difficulty:'medium',seed:'620100',route_seed:'42',instruction_seed:'42',num_routes:3,num_variants:2}},
  ...[['雪地 · Y 形岔路','snowy','95304','fork'],['沙漠 · 水渠石桥','desert','95307','bridge']]
    .map(([name,style,seed,require_feature]) => ({name, command_id:'difficulty', params:{
      difficulty:'easy',route_difficulty:'medium',style,seed,require_feature,num_routes:4,num_variants:3,
      block_layout:'irregular',junction_mode:'y',bridge_mode:'stream',landmark_set:'expanded',
      wording_set:'expanded',granularity:'natural'}})),
  {name:'离线 Mock 评测回放检查', command_id:'api_eval', params:{mode:'mock_replay'}},
  {name:'正式数据集完整性核验', command_id:'dataset_tools', params:{mode:'verify',dataset_id:'dataset'}},
];
const labels = {
  easy:'简单',medium:'中等',hard:'困难',on:'开启',off:'关闭',all:'全部',auto:'自动',
  plains:'平原',desert:'沙漠',snowy:'雪地',taiga:'针叶林',anchor:'按锚点',natural:'自然语言',
  generate:'生成指令',verify:'复验',build:'导入旧采集',merge:'合并数据集',new:'新建暂存数据集',
  dataset:'当前正式数据集',mock_replay:'离线单帧回放',mock_sim:'模拟决策 · 实机',online:'在线视觉模型',
  classic:'经典',expanded:'扩展',regular:'规则街区',irregular:'不规则街区',ring:'环形街区',
  plaza_grid:'广场路网',multi_cluster:'多中心路网',standard:'标准路口',y:'Y 形路口',
  stream:'跨水渠石桥',fork:'走 Y 形分支',bridge:'过桥',orthogonal:'正交',diagonal:'含斜路',
  daily:'日常',benchmark:'正式评测',normal:'普通',detour:'主动绕行',prefer:'优先多样化',
};
const worldKeys = ['seed','style','environment_difficulty','obstacle_difficulty','obstacle_mode',
  'dynamic_types','ordinal_mode','ordinal_template','ordinal_count','interaction_mode',
  'interaction_types','max_trigger_distance','button_side',
  'topology','block_layout','junction_mode','bridge_mode','landmark_set','reserve_seeds'];
const storageKey = 'mc-vln.command-presets.v1';
const $ = id => document.getElementById('cmd-' + id);
const element = (tag,text) => Object.assign(document.createElement(tag), {textContent:text});
const setOptions = (select, pairs) => select.replaceChildren(...pairs.map(([id,label]) => new Option(label,id)));

// Both entry points use the same allowlist and labels.
export function fillQuickLayout(container, catalog) {
  const fields = catalog.commands.difficulty.fields;
  container.replaceChildren();
  const seeds = fields.find(f => f.key === 'reserve_seeds');
  const label = element('label', seeds.label);
  label.append(Object.assign(document.createElement('input'), {name:seeds.key, placeholder:seeds.placeholder}));
  for (const key of ['topology','block_layout','junction_mode','bridge_mode','landmark_set','wording_set','require_feature']) {
    const field = fields.find(f => f.key === key);
    const wrapper = element('label', field.label);
    const select = document.createElement('select');
    select.name = key;
    const pairs = field.choices.map(v => [v, labels[v] || v]);
    if (key === 'require_feature') pairs.unshift(['','不限']);
    setOptions(select,pairs);
    wrapper.append(select);
    container.append(wrapper);
  }
  container.append(label);
}

export function createCommands({api,toast,catalog,onStart,onSelect}) {
  const types = $('type'), picker = $('preset'), shell = $('shell'), line = $('line');
  const inputs = new Map();
  let context, refreshing, busy = false, starting = false, preview, timer, revision = 0;
  let custom = [], freshWorld = {};
  setOptions(types,Object.entries(catalog.commands).map(([id,c]) => [id,c.title]));
  shell.value = catalog.platform;
  const schema = () => catalog.commands[types.value].fields;

  // Password fields are never read by previews, history refills or browser presets.
  function values() {
    const params = {};
    for (const [key,input] of inputs) {
      if (input.type === 'password') continue;
      // A disabled multiselect would reorder the world's CSV values by DOM order.
      // Let the server restore them directly from the locked map.
      if (input.disabled && input.multiple) continue;
      const value = input.multiple ? [...input.selectedOptions].map(o => o.value)
        : input.type === 'checkbox' ? input.checked : input.value.trim();
      if (value !== '' && (!Array.isArray(value) || value.length)) params[key] = value;
    }
    return params;
  }

  function resources(p) {
    const id = types.value;
    const paired = id === 'capture' || (id === 'instruction_gen' && p.mode === 'verify');
    const batches = context.batches.filter(b => b.status === 'ready' || (!paired && b.status === 'routes'));
    const maps = context.maps.filter(m => {
      if (id === 'world_verify') return true;
      if (m.formal) return false;
      if (id === 'difficulty') return m.reusable;
      if (id === 'capture' || id === 'instruction_gen') return batches.some(b => b.map_dir === m.id);
      return true;
    });
    const locked = new Set();
    if (!catalog.xvfb && !p.xvfb) locked.add('xvfb');
    const notes = [];
    if (context.index_error && ['api_eval','capture','dataset_tools'].includes(id)) notes.push(context.index_error);
    const options = {};
    if (id !== 'difficulty' || p.reuse_world) {
      options.map_dir = options.map_dirs = maps.map(m => [m.id,m.id === '.' ? m.name : m.id]);
      p.map_dir ??= maps[0]?.id;
    }
    if (id === 'difficulty' && p.reuse_world) {
      const world = maps.find(m => m.id === p.map_dir);
      for (const key of worldKeys) {
        locked.add(key);
        delete p[key];
      }
      if (world) {
        Object.assign(p,world.locked);
        const cluster = world.options.topology === 'multi_cluster';
        const routes = cluster ? ['easy','medium'] :
          world.options.road_geometry === 'orthogonal' ? ['easy'] : ['medium','hard'];
        options.route_difficulty = routes.map(v => [v,labels[v]]);
        if (!routes.includes(p.route_difficulty)) p.route_difficulty = routes.includes(p.difficulty) ? p.difficulty : routes[0];
        if (routes.length === 1) locked.add('route_difficulty');
        notes.push('世界参数已锁定。可选路线难度为' + routes.map(v => labels[v]).join('或') + '。');
      } else notes.push('没有匹配的难度记录。已有地图可使用生成路线或生成指令。');
    }
    if (id === 'instruction_gen' || id === 'capture') {
      const rows = batches.filter(b => b.map_dir === p.map_dir);
      options.batch_id = rows.map(b => [b.id,[b.batch,b.version,
        b.status === 'routes' ? '仅路线' : b.return_to_start ? '往返' : '单程'].join(' · ')]);
      p.batch_id ??= rows[0]?.id;
      const batch = rows.find(b => b.id === p.batch_id);
      if (paired) {
        p.return_to_start = Boolean(batch?.return_to_start);
        locked.add('return_to_start');
      }
      options.route_ids = (batch?.routes || []).map(r => [r.id,r.id]);
      if (id === 'capture') {
        const routes = (batch?.routes || []).filter(r => !p.route_ids?.length || p.route_ids.includes(r.id));
        options.variant_id = (routes[0]?.variants || []).filter(v => routes.every(r => r.variants.includes(v)))
          .map(v => [String(v),'变体 ' + v]);
      }
    }
    if (id === 'api_eval') {
      options.episode_id = context.episodes.map(e => [e.id,e.id + ' · ' + e.route_id]);
      if (!options.episode_id.length)
        notes.push('正式数据集暂无采集样本。可先配置采集，或到实验分析查看历史记录。');
      if (p.mode === 'online') {
        notes.push('服务端接口' + (catalog.has_api_url ? '已配置' : '未配置') +
          '，服务端密钥' + (catalog.has_api_key ? '已配置' : '未配置') + '。更换接口后请单独提供密钥。');
      }
    }
    if (id === 'dataset_tools') {
      options.dataset_id = options.dataset_ids = context.datasets.map(d => [d.id,labels[d.id] || d.id]);
    }
    if (p.output === 'dataset' && !p.append && context.datasets.some(d => d.id === 'dataset' && d.indexed)) {
      notes.push('正式数据集已有索引，请勾选追加或改为新建暂存数据集。');
    }
    if (id === 'unittest') options.target = context.tests.map(t => [t.id,t.name]);
    $('note').textContent = notes.join(' ');
    $('note').hidden = !notes.length;
    return {options,locked};
  }

  function control(field,value,choices,locked) {
    const {key,type,label,hint} = field;
    const wrapper = document.createElement('label');
    const input = document.createElement(choices ? 'select' : 'input');
    input.name = key;
    input.setAttribute('aria-label',label);
    input.disabled = locked;
    input.required = Boolean(field.required);
    if (choices) {
      input.multiple = type === 'multi' || type === 'resources';
      const selected = (Array.isArray(value) ? value : [value]).filter(v => v != null && v !== '').map(String);
      const pairs = [...choices];
      // Never silently replace a deleted resource with another map, batch or episode.
      for (const v of selected) {
        if (!choices.some(([id]) => id === v)) pairs.unshift([v,'不可用 · ' + v]);
      }
      if (input.multiple) input.size = Math.max(2,Math.min(5,pairs.length));
      else if (!pairs.length) pairs.push(['','暂无可用资源']);
      else if (!field.required && field.default == null && key !== 'route_difficulty') pairs.unshift(['','默认']);
      else if (key === 'route_difficulty' && choices.length === 3) pairs.unshift(['','跟随基础难度']);
      setOptions(input,pairs);
      if (selected.length) for (const option of input.options) option.selected = selected.includes(option.value);
      if (input.multiple || type === 'resource') wrapper.className = 'cmd-wide';
    } else if (type === 'bool') {
      input.type = 'checkbox';
      input.checked = value === true;
      wrapper.className = 'cmd-toggle';
    } else if (type === 'password') {
      input.type = 'password';
      input.autocomplete = 'new-password';
    } else {
      // Seeds stay decimal strings. Never use valueAsNumber or binary floating point.
      input.type = ['int','float'].includes(type) ? 'number' : 'text';
      input.value = Array.isArray(value) ? value.join(', ') : value ?? '';
      if (field.min != null) input.min = field.min;
      if (field.max != null) input.max = field.max;
      if (type === 'float') input.step = 'any';
      if (type === 'seed') input.maxLength = 20;
      input.placeholder = field.placeholder ?? (key.endsWith('_seed') ? '跟随世界' : type === 'width' ? 'auto' : '默认');
    }
    const title = element('span',label + (locked ? ' · 锁定' : ''));
    if (type === 'bool') wrapper.append(input,title);
    else wrapper.append(title,input);
    if (hint || input.multiple) wrapper.append(element('small',[hint,input.multiple && '按住 Ctrl 或 ⌘ 多选或取消'].filter(Boolean).join(' · ')));
    inputs.set(key,input);
    return wrapper;
  }

  function render(params) {
    const p = {};
    for (const f of schema()) {
      if (f.type !== 'password') p[f.key] = params[f.key] ?? f.default;
    }
    const {options,locked} = resources(p);
    if (options.variant_id && params.variant_id == null) p.variant_id = options.variant_id[0]?.[0];
    inputs.clear();
    $('core').replaceChildren();
    $('extra').replaceChildren();
    for (const f of schema()) {
      if (Object.entries(f.when || {}).some(([key, allowed]) => !allowed.includes(p[key]))) continue;
      const choices = options[f.key] || f.choices?.map(v => [v,labels[v] || v]);
      $(f.advanced ? 'extra' : 'core').append(control(f,p[f.key],choices,locked.has(f.key)));
    }
    $('advanced').hidden = !$('extra').childElementCount;
    $('plan').hidden = types.value !== 'difficulty';
    const needs = {
      difficulty:['numpy','nbtlib'], world_gen:['numpy','nbtlib'], world_verify:['numpy','nbtlib'],
      instruction_gen:['numpy'], capture:['PIL','numpy','nbtlib','minestudio'],
      api_eval:['PIL','numpy','nbtlib',...(p.mode === 'mock_replay' ? [] : ['minestudio'])],
      dataset_tools:['PIL','numpy','nbtlib'],
    };
    const missing = (needs[types.value] || []).filter(dep => !catalog.dependencies[dep]);
    $('warning').hidden = !missing.length;
    $('warning').textContent = '本机缺少 ' + missing.join('、') + '，可复制命令到配好依赖的环境。';
  }

  function buttons() {
    $('copy').disabled = !preview;
    $('plan').disabled = busy || starting || !preview;
    $('run').disabled = $('plan').disabled || !$('warning').hidden;
    $('status').textContent = busy ? '已有任务运行中' : starting ? '正在启动…' : '';
  }

  function invalidate(message) {
    clearTimeout(timer);
    preview = null;
    revision++;
    line.textContent = message;
    line.dataset.error = 'false';
    buttons();
  }

  async function update() {
    if (types.value==='api_eval' && !context?.episodes?.length) {
      invalidate('请先从正式数据集中选择采集样本。');
      return false;
    }
    invalidate('正在生成命令…');
    const ticket = revision;
    try {
      const result = await api('commands/preview',{command_id:types.value,params:values()},true);
      if (ticket !== revision) return false;
      preview = result;
      line.textContent = result[shell.value];
      buttons();
      return true;
    } catch (e) {
      if (ticket === revision) {
        line.textContent = e.message;
        line.dataset.error = 'true';
      }
      return false;
    }
  }

  function changed(event) {
    const input = event.target;
    if (input.type === 'password') return;
    const key = input.name;
    if (['mode','map_dir','batch_id','reuse_world','output','append','ordinal_mode'].includes(key)) {
      const p = values();
      if (key === 'reuse_world') {
        const keys = [...worldKeys,'route_difficulty'];
        if (p.reuse_world) freshWorld = Object.fromEntries(keys.map(k => [k,p[k]]));
        else {
          for (const k of keys) delete p[k];
          Object.assign(p,freshWorld);
        }
      }
      if (key === 'map_dir' || key === 'mode') delete p.batch_id;
      if (key === 'mode' && types.value === 'instruction_gen' && p.mode === 'verify' &&
          !context.batches.some(b => b.status === 'ready' && b.map_dir === p.map_dir)) delete p.map_dir;
      if (key === 'map_dir' || key === 'batch_id') {
        delete p.route_ids;
        delete p.variant_id;
      }
      if (key === 'mode' && p.mode === 'merge') p.output = 'new';
      render(p);
      // Keep the in-flight native checkbox click attached to the same control.
      if (input.type === 'checkbox' && inputs.has(key)) {
        inputs.get(key).replaceWith(input);
        inputs.set(key,input);
      }
      inputs.get(key)?.focus({preventScroll:true});
    } else if (key === 'route_ids') {
      const p = values();
      const variants = inputs.get('variant_id');
      setOptions(variants,resources(p).options.variant_id);
      if ([...variants.options].some(o => o.value === p.variant_id)) variants.value = p.variant_id;
    } else if (key === 'api_url') {
      inputs.get('api_key').value = '';
    }
    invalidate('正在生成命令…');
    timer = setTimeout(update,160);
  }
  $('fields').oninput = changed;

  async function refresh() {
    if (refreshing) return refreshing;
    invalidate('正在刷新资源…');
    $('refresh').disabled = true;
    refreshing = (async () => {
      try {
        context = await api('context');
        render(values());
        return await update();
      } catch (e) {
        invalidate(e.message);
        line.dataset.error = 'true';
        return false;
      } finally {
        refreshing = null;
        $('refresh').disabled = false;
      }
    })();
    return refreshing;
  }

  async function select(command_id,params = {},preset = '') {
    if (!Object.hasOwn(catalog.commands,command_id)) return false;
    if (!context) await refresh();
    if (!context) return false;
    types.value = command_id;
    onSelect?.(command_id);
    freshWorld = {};
    picker.value = preset;
    $('rename').hidden = $('remove').hidden = !preset || Number(preset) < presets.length;
    $('fields').scrollTop = 0;
    $('advanced').open = false;
    render(params);
    return update();
  }

  async function start(planOnly = false) {
    if (!preview || busy || starting || (!planOnly && !$('warning').hidden)) return;
    const command_id = types.value;
    const params = {...preview.params};
    if (planOnly) {
      params.plan_only = true;
      // A resource refresh after the dry run must preserve its generated world seed.
      if (!inputs.get('seed').value) inputs.get('seed').value = params.seed;
    }
    if (command_id === 'api_eval' && params.mode === 'online') {
      if (!confirm('将向' + (params.api_url || '服务端配置的模型接口') + '发送 ' + params.episode_id +
        ' 的画面和指令，模型为 ' + params.model + '，最多调用 ' + (params.max_calls || 1) + ' 次，可能产生费用。确认运行？')) return;
      const password = inputs.get('api_key');
      if (password.value) params.api_key = password.value;
      password.value = '';
    }
    starting = true;
    buttons();
    try {
      const task = api('jobs/start',{command_id,params},true);
      delete params.api_key;
      const job = await task;
      onStart(job);
    } catch (e) { toast(e.message); }
    finally { starting = false; buttons(); }
  }

  async function rerun(job) {
    if (!await select(job.command_id,job.params)) return;
    if (job.command_id === 'api_eval' && job.params.mode === 'online' &&
        (!catalog.has_api_key || job.params.api_url)) {
      inputs.get('api_key').focus();
      return toast('已回填在线评测参数。请核对接口并按需填写本次密钥后运行。');
    }
    return start(Boolean(job.params.plan_only));
  }

  function listPresets() {
    setOptions(picker,[['','常用预设…'], ...presets.concat(custom).map((p,i) => [i,p.name])]);
    $('rename').hidden = $('remove').hidden = true;
  }
  function store(next,index) {
    try { localStorage.setItem(storageKey,JSON.stringify(next)); }
    catch { return toast('浏览器无法保存预设，请检查本地存储权限与空间。'); }
    custom = next;
    listPresets();
    if (index != null) {
      picker.value = String(index + presets.length);
      $('rename').hidden = $('remove').hidden = false;
    }
  }
  function editPreset(rename) {
    const dialog = $('preset-dialog'), name = $('name');
    const index = rename ? Number(picker.value) - presets.length : custom.length;
    name.value = rename ? custom[index].name : '';
    dialog.querySelector('h2').textContent = rename ? '重命名预设' : '保存预设';
    $('accept').onclick = () => {
      if (!name.value.trim()) return name.focus();
      const next = custom.slice();
      const record = rename ? next[index] : {command_id:types.value,params:values()};
      next[index] = {...record,name:name.value.trim()};
      dialog.close();
      store(next,index);
    };
    dialog.showModal();
    name.select();
  }
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || '[]');
    custom = saved.filter(p => p?.name && p.params && Object.hasOwn(catalog.commands,p.command_id));
    for (const p of custom) delete p.params.api_key;
  } catch { custom = []; }
  listPresets();
  picker.onchange = () => {
    const preset = presets.concat(custom)[picker.value];
    if (preset) select(preset.command_id,preset.params,picker.value);
    else $('rename').hidden = $('remove').hidden = true;
  };
  $('save').onclick = () => editPreset(false);
  $('rename').onclick = () => editPreset(true);
  $('dismiss').onclick = () => $('preset-dialog').close();
  $('remove').onclick = () => {
    const index = Number(picker.value) - presets.length;
    if (confirm('删除预设「' + custom[index].name + '」？')) store(custom.filter((_,i) => i !== index));
  };
  shell.onchange = () => { if (preview) line.textContent = preview[shell.value]; };
  $('copy').onclick = async () => {
    try { await navigator.clipboard.writeText(line.textContent); toast('已复制命令'); }
    catch { toast('请选中预览文本手动复制'); }
  };
  $('plan').onclick = () => start(true);
  $('run').onclick = () => start();
  $('refresh').onclick = refresh;
  $('reset').onclick = types.onchange = () => select(types.value);
  return {select,refresh,rerun,setBusy(value) { busy = value; buttons(); }};
}
