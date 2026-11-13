(() => {
  const form = document.getElementById('sourceAccessForm');
  if (!form) return;
  const mode = document.getElementById('sourceAccessMode');
  const subject = document.getElementById('sourceAccessSubject');
  const sources = document.getElementById('sourceAccessSources');
  const purposes = document.getElementById('sourceAccessPurposes');
  const confirmed = document.getElementById('sourceAccessConfirmed');
  const meta = document.getElementById('sourceAccessMeta');
  const result = document.getElementById('sourceAccessResult');
  const save = document.getElementById('sourceAccessSave');

  async function request(options) {
    const response = await fetch('/api/settings/source-access', options);
    const data = await response.json();
    if (!response.ok || data.success === false) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }
  function updateEnabled() {
    const enabled = mode.value === 'owner_confirmed';
    confirmed.disabled = !enabled;
    subject.disabled = !enabled;
    sources.querySelectorAll('input').forEach(input => { input.disabled = !enabled; });
    purposes.querySelectorAll('input').forEach(input => { input.disabled = !enabled; });
  }
  function render(data) {
    mode.value = data.mode === 'owner_confirmed' ? 'owner_confirmed' : 'documented';
    subject.value = data.licensee_subject || data.registry_licensee_subject || '';
    confirmed.checked = data.mode === 'owner_confirmed' && data.confirmed === true;
    purposes.replaceChildren();
    const purposeNames = {display_history: '历史展示', current_review: '当前研判', historical_research: '本地历史研究（离线诊断）'};
    Object.entries(purposeNames).forEach(([id, name]) => {
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox'; input.value = id;
      input.checked = (data.purposes || []).includes(id);
      label.append(input, document.createTextNode(` ${name}`));
      purposes.append(label);
    });
    sources.replaceChildren();
    (data.sources || []).forEach(source => {
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.value = source.id;
      input.checked = (data.confirmed_sources || []).includes(source.id);
      label.append(input, document.createTextNode(` ${source.name}`));
      sources.append(label);
    });
    meta.textContent = data.mode === 'owner_confirmed' ? '按负责人确认开放' : data.mode === 'invalid' ? '配置无效' : '按书面登记校验';
    result.textContent = data.mode === 'invalid' ? '访问配置无效，请重新保存。' :
      `当前环境：${data.environment || '未登记'}${data.confirmed_at ? `；确认时间：${data.confirmed_at}` : ''}；供应商连接状态需实际请求验证。`;
    if (data.confirmed_environment && data.confirmed_environment !== data.environment) {
      result.textContent = '确认环境与当前环境不一致，请核对来源后重新保存。';
    }
    updateEnabled();
    save.disabled = false;
  }
  mode.addEventListener('change', updateEnabled);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    save.disabled = true;
    result.textContent = '保存中…';
    try {
      const data = await request({
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          mode: mode.value, licensee_subject: subject.value,
          confirmed: confirmed.checked,
          purposes: [...purposes.querySelectorAll('input:checked')].map(input => input.value),
          confirmed_sources: [...sources.querySelectorAll('input:checked')].map(input => input.value),
        }),
      });
      render(data.source_access);
      result.textContent = `配置已保存并即时生效。${result.textContent}`;
    } catch (error) {
      result.textContent = error.message;
      save.disabled = false;
    }
  });
  request().then(render).catch(error => { result.textContent = `读取访问配置失败：${error.message}`; });
})();

(() => {
  const form = document.getElementById('dataSourcePriorityForm');
  if (!form) return;
  const controls = [...form.querySelectorAll('[data-source-rank]')];
  const meta = document.getElementById('dataSourcePriorityMeta');
  const path = document.getElementById('dataSourcePriorityPath');
  const defaultOrder = ['eastmoney', 'sina', 'baostock', 'tushare', 'pingan_terminal'];

  async function request(url, options) {
    const response = await fetch(url, options);
    const data = await response.json();
    if (!response.ok || data.success === false) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    return data;
  }

  function render(settings) {
    const config = settings.data_sources || {};
    const order = Array.isArray(config.daily_ohlcv_priority) ? config.daily_ohlcv_priority : defaultOrder;
    controls.forEach(control => {
      const index = order.indexOf(control.dataset.sourceRank);
      control.value = String(index >= 0 ? index + 1 : defaultOrder.indexOf(control.dataset.sourceRank) + 1);
    });
    path.textContent = config.config_path ? `个人配置：${config.config_path}` : '';
    if (meta) meta.textContent = '顺序已读取；来源权限仍逐项校验';
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const ranks = controls.map(control => Number(control.value));
    if (ranks.length !== 5 || new Set(ranks).size !== 5) {
      if (meta) meta.textContent = '五个来源的等级必须各不相同';
      return;
    }
    const priority = controls
      .map(control => ({source: control.dataset.sourceRank, rank: Number(control.value)}))
      .sort((a, b) => a.rank - b.rank)
      .map(item => item.source);
    const button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    if (meta) meta.textContent = '保存中…';
    try {
      const result = await request('/api/settings/data-sources', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({daily_ohlcv_priority: priority}),
      });
      render(result.settings || {});
      if (meta) meta.textContent = '顺序已保存；来源权限仍逐项校验';
    } catch (error) {
      if (meta) meta.textContent = `保存失败：${error.message}`;
    } finally {
      if (button) button.disabled = false;
    }
  });

  request('/api/settings').then(render).catch(error => {
    if (meta) meta.textContent = `读取失败：${error.message}`;
  });
})();
