/* 病房前端升级页签交互 — 对应桌面版 病房升级.pyw（Web/床头/床旁/看板，本地解压 + SFTP 上传）
   工具函数与状态灯复用 App.upgradeApi()；后端逻辑见 order_packager_core/ward_upgrade.py。
   流程：选升级目录 → 扫描自动探测各项包/目录 → 勾选要升级的项（可改路径）→
        验证凭据(自愈) → 启动任务 → SSE 实时日志 + 进度。 */
var Up = (function () {
  var api = null;
  var servers = [];
  var lastScan = {};        // key → 扫描结果（含 kind / remote / label）
  var dirs = [];            // 搜索结果 SVN 订单目录
  var histRecords = [];
  var histSel = -1;
  var busy = false;
  var starting = false;
  var stream = null;
  var inited = false;

  function $(id) { return document.getElementById(id); }

  function currentHost() {
    var sel = $('upServerSelect');
    return sel.value === '__manual__' ? api.val('upHostManual') : sel.value;
  }

  // ── 服务器 ────────────────────────────────────────
  function loadServers() {
    return api.req('GET', '/api/upgrade/servers').then(function (res) {
      if (!res.ok) { api.toast('读取服务器列表失败'); return; }
      servers = res.data.servers || [];
      var last = res.data.last_server || '';
      var html = servers.map(function (s) {
        return '<option value="' + api.esc(s.host) + '">' + api.esc(s.host) +
          '（' + api.esc(s.name) + '）</option>';
      }).join('');
      html += '<option value="__manual__">手动输入…</option>';
      $('upServerSelect').innerHTML = html;
      if (last && servers.some(function (s) { return s.host === last; })) {
        $('upServerSelect').value = last;
      } else if (servers.length) {
        $('upServerSelect').value = servers[0].host;
      } else {
        $('upServerSelect').value = '__manual__';
      }
      onServerChange();
    });
  }

  function onServerChange() {
    var manual = $('upServerSelect').value === '__manual__';
    $('upHostManualRow').style.display = manual ? '' : 'none';
    if (manual) return;
    var host = $('upServerSelect').value;
    for (var i = 0; i < servers.length; i++) {
      if (servers[i].host === host) {
        $('upUsername').value = servers[i].name || 'root';
        $('upPassword').value = servers[i].password || '';
        return;
      }
    }
  }

  function selectServer(host, username) {
    var sel = $('upServerSelect');
    var found = false;
    for (var i = 0; i < sel.options.length; i++) {
      if (sel.options[i].value === host) { found = true; break; }
    }
    if (found) { sel.value = host; onServerChange(); }
    else { sel.value = '__manual__'; onServerChange(); $('upHostManual').value = host; }
    if (username) $('upUsername').value = username;
  }

  function saveServer() {
    var host = currentHost();
    var password = api.val('upPassword');
    if (!host || !password) { api.toast('请填写服务器地址和密码'); return; }
    api.req('POST', '/api/upgrade/server/save', {
      host: host, username: api.val('upUsername') || 'root', password: password
    }).then(function (res) {
      if (!res.ok) { api.toast(api.detailOf(res).message || '保存失败'); return; }
      api.toast('已保存到 testServer.json（桌面版共用）');
      loadServers().then(function () { selectServer(host); });
    });
  }

  // ── 关键字搜索目录 → 选定升级目录 → 扫描 ───────────
  function doSearch() {
    var kw = api.val('upKeyword');
    if (!kw) { api.toast('请输入关键字'); return; }
    $('btnUpSearch').disabled = true;
    api.req('POST', '/api/upgrade/search', {keyword: kw}).then(function (res) {
      $('btnUpSearch').disabled = false;
      if (!res.ok) { api.toast(api.detailOf(res).message || '搜索失败'); return; }
      dirs = res.data.dirs || [];
      $('upDirCount').textContent = dirs.length ? dirs.length + ' 个' : '';
      $('upDirList').innerHTML = dirs.length ? dirs.map(function (x, i) {
        return '<li data-d="' + i + '"><div class="name">' + api.esc(x.name) +
          '</div><div class="sub">更新 ' + api.esc(x.mtime_str || '') + '</div></li>';
      }).join('') : '<li class="empty">' + api.esc(res.data.notice || '无匹配目录') + '</li>';
      if (dirs.length) { pickDir(0, true); setNotice('已自动选中最新目录：' + dirs[0].name); }
      else if (res.data.notice) { setNotice(res.data.notice); }
    }).catch(function (e) {
      $('btnUpSearch').disabled = false;
      api.toast('搜索请求异常：' + e);
    });
  }

  function pickDir(i, auto) {
    var d = dirs[i];
    if (!d) return;
    Array.prototype.forEach.call($('upDirList').querySelectorAll('li'), function (x) { x.classList.remove('selected'); });
    var li = $('upDirList').querySelector('li[data-d="' + i + '"]');
    if (li) li.classList.add('selected');
    $('upDir').value = d.package_dir || d.path;
    if (!auto) setNotice('已选择目录：' + d.name);
    scan();
  }

  // ── 扫描目录 → 渲染选项 ───────────────────────────
  function scan() {
    var dir = api.val('upDir');
    if (!dir) { api.toast('请先选择或填写升级文件目录'); return; }
    setErrors([]);
    $('btnUpScan').disabled = true;
    api.req('POST', '/api/upgrade/scan', {upgrade_dir: dir}).then(function (res) {
      $('btnUpScan').disabled = false;
      if (!res.ok) { api.toast(api.detailOf(res).message || '扫描失败'); return; }
      lastScan = res.data.options || {};
      renderOptions(lastScan);
      var found = Object.keys(lastScan).filter(function (k) { return lastScan[k].found; });
      setNotice(found.length ? ('已探测：' + found.map(function (k) { return lastScan[k].label; }).join('、'))
                             : '该目录未自动找到任何升级包，可手动填写路径');
    }).catch(function (e) {
      $('btnUpScan').disabled = false;
      api.toast('扫描请求异常：' + e);
    });
  }

  function renderOptions(map) {
    var order = ['web', 'bedhead', 'bedside', 'kanban'];
    var html = order.map(function (key) {
      var o = map[key] || {};
      var label = o.label || key;
      var hint = '→ ' + (o.remote || '');
      if (o.found) hint += '　·　探测到：' + (o.kind === 'dir' ? '目录 ' : '') + (o.name || '');
      else hint += '　·　未自动找到，可手动填路径';
      // 默认勾选：Web 总勾，其余探测到才勾
      var checked = (key === 'web' || o.found) ? ' checked' : '';
      return '<div class="opt-row">' +
        '<label class="check"><input type="checkbox" data-key="' + key + '"' + checked + '> ' +
        api.esc(label) + '</label>' +
        '<div class="inline"><input type="text" data-path="' + key + '" value="' +
        api.esc(o.path || '') + '" placeholder="升级包 / 目录绝对路径"></div>' +
        '<div class="opt-target' + (o.found ? '' : ' miss') + '">' + api.esc(hint) + '</div>' +
        '</div>';
    }).join('');
    $('upOptions').innerHTML = html;
  }

  function collectTasks() {
    var tasks = [];
    var errs = [];
    Array.prototype.forEach.call($('upOptions').querySelectorAll('[data-key]'), function (cb) {
      if (!cb.checked) return;
      var key = cb.getAttribute('data-key');
      var input = $('upOptions').querySelector('[data-path="' + key + '"]');
      var path = (input && input.value || '').trim().replace(/^"|"$/g, '');
      var kind = (lastScan[key] && lastScan[key].kind) || 'package';
      // 手动填路径时按存在性推断类型：是目录→dir，否则→package
      if (!lastScan[key] || !lastScan[key].found) kind = /[\\/]$/.test(path) ? 'dir' : 'package';
      if (!path) { errs.push('「' + ((lastScan[key] && lastScan[key].label) || key) + '」未指定升级包/目录'); return; }
      tasks.push({key: key, kind: kind, path: path});
    });
    return {tasks: tasks, errs: errs};
  }

  // ── 升级流程：验证凭据 → 启动任务 ─────────────────
  function setErrors(list) {
    $('upErrors').innerHTML = (list || []).map(function (e) {
      return '<div>• ' + api.esc(e) + '</div>';
    }).join('');
  }
  function setNotice(t) { $('upNotices').textContent = t || ''; }
  function authHint(t) { $('upAuthHint').textContent = t || ''; }

  function setBusy(flag, status) {
    busy = flag;
    $('btnUpStart').disabled = flag || starting;
    $('btnUpStop').disabled = !flag;
    api.setStatus('upgrade', status || 'idle');
    if (!flag) {
      $('upProgressWrap').hidden = true;
      $('upProgressBar').style.width = '0';
    }
  }

  function start() {
    if (busy || starting) { api.toast('已有升级任务在跑'); return; }
    var host = currentHost();
    if (!host) { api.toast('请选择或输入服务器地址'); return; }
    var col = collectTasks();
    if (col.errs.length) { setErrors(col.errs); return; }
    if (!col.tasks.length) { setErrors(['请至少勾选一项升级内容']); return; }
    setErrors([]);
    setNotice('');
    starting = true;
    $('btnUpStart').disabled = true;
    authHint('🔑 正在验证服务器凭据…（旧密码失效会自动轮试默认凭据）');
    api.req('POST', '/api/upgrade/auth', {
      host: host, username: api.val('upUsername'), password: $('upPassword').value.trim()
    }).then(function (res) {
      var d = res.ok ? res.data : {status: 'error', message: api.detailOf(res).message || ('验证请求失败（' + res.status + '）')};
      if (d.status === 'ok') {
        $('upUsername').value = d.username || 'root';
        $('upPassword').value = d.password || '';
        authHint('✅ 凭据已验证');
        loadServers().then(function () { selectServer(d.host, d.username); doStart(d, col.tasks); });
        return;
      }
      starting = false;
      $('btnUpStart').disabled = false;
      if (d.status === 'need_password' || d.status === 'auth_failed') {
        $('upPassword').value = '';
        $('upPassword').focus();
        authHint('⚠️ ' + (d.message || '请输入新密码后重试'));
        setErrors([d.message || '密码认证失败，请输入新密码']);
      } else {
        authHint('');
        setErrors([d.message || '凭据验证失败']);
      }
    }).catch(function (e) {
      starting = false;
      $('btnUpStart').disabled = false;
      authHint('');
      setErrors(['凭据验证请求异常：' + e]);
    });
  }

  function doStart(creds, tasks) {
    api.req('POST', '/api/upgrade/start', {
      host: creds.host, username: creds.username, password: creds.password, tasks: tasks
    }).then(function (res) {
      starting = false;
      if (!res.ok) {
        $('btnUpStart').disabled = false;
        var d = api.detailOf(res);
        setErrors(d.errors.length ? d.errors : [d.message || '任务未能启动']);
        return;
      }
      $('upProgressText').textContent = '';
      setBusy(true, 'running');
      clearLog();
    }).catch(function (e) {
      starting = false;
      $('btnUpStart').disabled = false;
      setErrors(['启动请求异常：' + e]);
    });
  }

  function stop() {
    api.req('POST', '/api/upgrade/stop').then(function (res) {
      if (!res.ok) api.toast(api.detailOf(res).message || '停止失败');
    });
  }

  // ── SSE ───────────────────────────────────────────
  function openStream() {
    closeStream();
    stream = new EventSource('/api/upgrade/progress');
    stream.onmessage = function (e) {
      try { handleEvent(JSON.parse(e.data)); } catch (err) { }
    };
    stream.onerror = function () {
      if (stream && stream.readyState === EventSource.CLOSED) setTimeout(openStream, 3000);
    };
  }
  function closeStream() { if (stream) { stream.close(); stream = null; } }

  function handleEvent(ev) {
    switch (ev.type) {
      case 'init':
        var st = ev.status || {};
        renderSnapshot(st.logs || []);
        busy = !!st.busy;
        setBusy(busy, st.status || 'idle');
        if (st.stage && st.stage.name) setNotice('当前阶段：' + st.stage.name);
        break;
      case 'start':
        clearLog();
        setBusy(true, 'running');
        break;
      case 'stage':
        if (ev.stage) setNotice('阶段 ' + (ev.stage.index || '') + '/' + (ev.stage.total || '') + '：' + ev.stage.name);
        break;
      case 'log':
        appendLog(ev.line);
        break;
      case 'file_progress':
        $('upProgressText').textContent = '上传 ' + (ev.file || '') + '：' + (ev.percent || 0) + '%';
        break;
      case 'progress':
        $('upProgressWrap').hidden = false;
        $('upProgressBar').style.width = (ev.percent || 0) + '%';
        $('upProgressText').textContent = '已上传文件 ' + (ev.index || 0) + '/' + (ev.total || 0) + '：' + (ev.file || '');
        break;
      case 'status':
        api.setStatus('upgrade', ev.status);
        break;
      case 'complete':
        setBusy(false, 'done');
        setNotice('前端升级完成，用时 ' + (ev.elapsed || 0) + 's');
        api.toast('✅ 病房前端升级完成');
        loadHistory();
        break;
      case 'error':
        setErrors([ev.error]);
        setBusy(false, 'error');
        break;
      case 'stopped':
        setBusy(false, 'stopped');
        break;
      case 'finish':
        closeStream();
        setTimeout(openStream, 600);
        break;
      default:
        break;
    }
  }

  // ── 日志 ──────────────────────────────────────────
  function appendLog(line) {
    var box = $('upLog');
    var span = document.createElement('span');
    var cls = api.logClass(line);
    if (cls) span.className = cls;
    span.textContent = line + '\n';
    box.appendChild(span);
    while (box.childNodes.length > 2000) box.removeChild(box.firstChild);
    box.scrollTop = box.scrollHeight;
  }
  function renderSnapshot(lines) { $('upLog').innerHTML = ''; lines.forEach(appendLog); }
  function clearLog() { $('upLog').innerHTML = ''; }

  // ── 历史 ──────────────────────────────────────────
  function loadHistory() {
    api.req('GET', '/api/upgrade/history').then(function (res) {
      if (!res.ok) return;
      histRecords = res.data.records || [];
      $('upHistCount').textContent = histRecords.length + ' 条';
      $('upHistoryList').innerHTML = histRecords.length ? histRecords.map(function (r, i) {
        return '<li data-h="' + i + '"><div class="name">' + api.esc(r.server || '') +
          (r.upgrade_dir ? ' [' + api.esc(String(r.upgrade_dir).replace(/[\\/]+$/, '').split(/[\\/]/).pop()) + ']' : '') +
          '</div><div class="sub">' + api.esc(r.timestamp || '') + '</div>' +
          '<div class="sub">' + api.esc(r.options || '') + '</div></li>';
      }).join('') : '<li class="empty">暂无记录</li>';
    });
  }
  function applyHistory() {
    if (histSel < 0 || !histRecords[histSel]) { api.toast('先点击选中一条历史记录'); return; }
    var r = histRecords[histSel];
    selectServer(r.server || '', r.username);
    if (r.upgrade_dir) { $('upDir').value = r.upgrade_dir; scan(); }
    setNotice('已回填升级历史：' + (r.timestamp || ''));
  }
  function deleteHistory() {
    if (histSel < 0) { api.toast('先选中一条记录'); return; }
    api.req('DELETE', '/api/upgrade/history?index=' + histSel).then(function (res) {
      if (!res.ok) { api.toast(api.detailOf(res).message || '删除失败'); return; }
      histSel = -1;
      loadHistory();
    });
  }

  // ── 初始化 ────────────────────────────────────────
  function bind() {
    $('upServerSelect').addEventListener('change', onServerChange);
    $('btnUpSaveServer').addEventListener('click', saveServer);
    $('btnUpScan').addEventListener('click', scan);
    $('btnUpSearch').addEventListener('click', doSearch);
    $('upKeyword').addEventListener('keydown', function (e) { if (e.key === 'Enter') doSearch(); });
    $('upDirList').addEventListener('click', function (e) {
      var li = e.target.closest ? e.target.closest('li[data-d]') : null;
      if (li) pickDir(+li.getAttribute('data-d'), false);
    });
    $('upDir').addEventListener('change', scan);
    $('btnUpStart').addEventListener('click', start);
    $('btnUpStop').addEventListener('click', stop);
    $('btnUpClearLog').addEventListener('click', clearLog);
    $('upHistoryList').addEventListener('click', function (e) {
      var li = e.target.closest ? e.target.closest('li[data-h]') : null;
      if (!li) return;
      histSel = +li.getAttribute('data-h');
      Array.prototype.forEach.call($('upHistoryList').querySelectorAll('li'), function (x) { x.classList.remove('selected'); });
      li.classList.add('selected');
    });
    $('btnUpHistApply').addEventListener('click', applyHistory);
    $('btnUpHistDelete').addEventListener('click', deleteHistory);
  }

  function init() {
    if (inited) return;
    inited = true;
    api = App.upgradeApi();
    bind();
    loadServers();
    loadHistory();
    openStream();
    // 回填上次的升级目录（若配置里有）
    api.req('GET', '/api/config').then(function (res) {
      if (res.ok && res.data.config && res.data.config.upgrade_dir) {
        $('upDir').value = res.data.config.upgrade_dir;
      }
    });
  }

  return {init: init};
})();

document.addEventListener('DOMContentLoaded', function () { Up.init(); });
