/* 本地服务大厅前端：状态轮询 + 一键启停 + 日志查看 */
var Hub = (function () {
  var services = [];
  var logSid = null;
  var timer = null;
  var pendingStart = {};   // sid -> t0，统计启动耗时
  var lanIps = [];
  var modalSid = null;
  var modalMode = 'log';   // log | check
  var modalKind = 'run';   // run | build（日志弹窗展示哪份日志）
  var gitInfo = {};        // sid -> {current, dirty, local, remote}
  var gitSid = null;       // 分支弹窗当前服务

  var STATUS_LABELS = {
    running: '● Hub 启动中',
    external: '● 外部启动',
    unresponsive: '● 无响应',
    stopped: '○ 未运行',
  };

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function toast(msg, ms) {
    var t = $('toast');
    t.textContent = msg;
    t.style.display = 'block';
    clearTimeout(t._h);
    t._h = setTimeout(function () { t.style.display = 'none'; }, ms || 2500);
  }

  // 服务地址用当前页面的 host 拼，手机/其他电脑访问时点开也是局域网地址
  function svcUrl(s) {
    var scheme = s.scheme || 'http';
    return scheme + '://' + location.hostname + ':' + s.port + '/';
  }

  // 只有从 Hub 所在机器访问时，“打开目录”才有意义
  function isLocal() {
    var h = location.hostname;
    return h === 'localhost' || h === '127.0.0.1' || lanIps.indexOf(h) >= 0;
  }

  function fmtUptime(startedAt) {
    var t = new Date(String(startedAt).replace(' ', 'T'));
    if (isNaN(t.getTime())) return '';
    var m = Math.floor((Date.now() - t.getTime()) / 60000);
    if (m < 1) return '<1分钟';
    if (m < 60) return m + '分钟';
    return Math.floor(m / 60) + '小时' + (m % 60 ? ' ' + (m % 60) + '分' : '');
  }

  function loadHubInfo() {
    fetch('/api/hub/info').then(function (r) { return r.json(); }).then(function (d) {
      lanIps = d.lan_ips || [];
      var el = $('hubAddr');
      if (lanIps.length) {
        var url = 'http://' + lanIps[0] + ':' + d.port;
        el.innerHTML = '手机/其他设备访问：<a href="' + url + '" target="_blank">' + url + '</a>';
      }
    }).catch(function () { });
  }

  function load() {
    fetch('/api/services').then(function (r) { return r.json(); }).then(function (d) {
      services = d.services || [];
      services.forEach(function (s) {
        if (pendingStart[s.id] && s.status === 'running') {
          toast(s.name + ' 启动成功，用时 ' + ((Date.now() - pendingStart[s.id]) / 1000).toFixed(1) + 's');
          delete pendingStart[s.id];
        } else if (pendingStart[s.id] && s.status === 'stopped'
                   && Date.now() - pendingStart[s.id] > 15000) {
          toast(s.name + ' 未能启动，请查看日志', 4000);
          delete pendingStart[s.id];
        }
      });
      render();
      loadGitInfo(false);
    }).catch(function () { });
  }

  // 分支信息只在首次与 git 操作后拉取，不随 5 秒轮询跑，避免频繁调 git
  function loadGitInfo(force) {
    services.forEach(function (s) {
      if (!s.has_git) return;
      if (gitInfo[s.id] && !force) return;
      fetch('/api/services/' + s.id + '/git/branches').then(function (r) { return r.json(); })
        .then(function (d) { gitInfo[s.id] = d; render(); })
        .catch(function () { });
    });
  }

  function render() {
    var html = '';
    services.forEach(function (s) {
      html += '<div class="svc-card">';
      html += '<div class="svc-head"><span class="svc-icon">' + s.icon + '</span>' +
        '<span class="svc-name">' + esc(s.name) + '</span>' +
        '<span class="status-chip ' + s.status + '">' + (STATUS_LABELS[s.status] || s.status) + '</span></div>';
      html += '<div class="svc-desc">' + esc(s.desc) + '</div>';
      html += '<div class="svc-meta">端口 ' + s.port;
      if (s.started_at) {
        html += ' · ' + (s.claimed ? '接管于 ' : '启动于 ') + esc(s.started_at);
        var up = fmtUptime(s.started_at);
        if (up) html += ' · 已运行 ' + up;
      }
      if (s.pid) html += ' · PID ' + s.pid;
      html += '</div>';
      html += '<div class="svc-meta">' + esc(s.path) + '</div>';

      if (s.has_git) {
        var gi = gitInfo[s.id];
        html += '<div class="svc-git">';
        html += '<span class="git-branch">⑂ '
          + (gi && gi.current ? '<b>' + esc(gi.current) + '</b>' : '分支') + '</span>';
        if (gi && gi.dirty && gi.dirty.length) {
          html += '<span class="git-dirty-tag" title="工作区有未提交改动">✎ '
            + gi.dirty.length + ' 处改动</span>';
        }
        html += '<button class="btn" onclick="Hub.gitPanel(\'' + s.id + '\')">⑂ 分支</button>';
        html += '<button class="btn"' + (s.building ? ' disabled' : '')
          + ' onclick="Hub.gitPull(\'' + s.id + '\')">⬇ 拉取</button>';
        html += '</div>';
      }

      html += '<div class="svc-actions">';
      if (s.has_build) {
        html += '<button class="btn"' + (s.building ? ' disabled' : '')
          + ' onclick="Hub.rebuild(\'' + s.id + '\')" title="' + esc(s.build_label || '打包') + '">'
          + (s.building ? '⏳ 打包中…' : '📦 打包并重启') + '</button>';
      }
      if (s.status === 'stopped') {
        html += '<button class="btn btn-primary" onclick="Hub.start(\'' + s.id + '\')">▶ 启动</button>';
      } else {
        html += '<a class="btn btn-primary" href="' + svcUrl(s) + '" target="_blank">↗ 打开</a>';
        if (s.status === 'running') {
          html += '<button class="btn btn-danger" onclick="Hub.stop(\'' + s.id + '\')">⏹ 停止</button>';
          html += '<button class="btn" onclick="Hub.showLog(\'' + s.id + '\')">📜 日志</button>';
        } else if (s.status === 'external') {
          html += '<button class="btn" onclick="Hub.claim(\'' + s.id + '\')">🙋 接管</button>';
        } else if (s.status === 'unresponsive') {
          html += '<button class="btn btn-primary" onclick="Hub.forceRestart(\'' + s.id + '\')">🔁 强制重启</button>';
          html += '<button class="btn btn-danger" onclick="Hub.stop(\'' + s.id + '\')">⏹ 强停</button>';
        }
      }
      html += '<button class="btn" onclick="Hub.runCheck(\'' + s.id + '\')">🔧 自检</button>';
      if (isLocal()) html += '<button class="btn" onclick="Hub.openFolder(\'' + s.id + '\')">📁</button>';
      html += '</div></div>';
    });
    $('cardGrid').innerHTML = html || '<div class="svc-desc">注册表为空</div>';
  }

  function start(sid) {
    pendingStart[sid] = Date.now();
    doStart(sid, false);
    setTimeout(load, 4000);
    setTimeout(load, 9000);
  }

  function doStart(sid, force) {
    toast('启动中，首次拉起约需几秒…');
    fetch('/api/services/' + sid + '/start?force=' + (force ? 1 : 0), { method: 'POST' })
      .then(function (r) {
        return r.json().then(function (d) { return { ok: r.ok, d: d }; });
      }).then(function (res) {
        if (!res.ok) throw new Error(res.d.detail || '启动失败');
        if (res.d.need_confirm) {
          delete pendingStart[sid];
          var bad = res.d.checks.filter(function (c) { return !c.ok; });
          var msg = '预检未通过：\n' + bad.map(function (c) {
            return '❌ ' + c.label + ' — ' + c.detail;
          }).join('\n') + '\n\n仍要启动吗？';
          if (confirm(msg)) { pendingStart[sid] = Date.now(); doStart(sid, true); }
        }
        if (res.d.warning) toast(res.d.warning, 6000);
        setTimeout(load, 1200);
      }).catch(function (e) {
        delete pendingStart[sid];
        toast(e.message, 3500);
        load();
      });
  }

  function stop(sid) {
    if (!confirm('确定停止该服务？未保存的任务会中断。')) return;
    fetch('/api/services/' + sid + '/stop', { method: 'POST' }).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (res) {
      if (!res.ok) throw new Error(res.d.detail || '停止失败');
      setTimeout(load, 1200);
    }).catch(function (e) { toast(e.message, 3500); load(); });
  }

  // 强制重启：按端口反查真实占用者杀掉再启动，用于"端口被占但服务不应答"
  function forceRestart(sid) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    var name = s ? s.name : sid;
    var port = s ? s.port : '?';
    if (!confirm('将结束占用端口 ' + port + ' 的进程，然后重新启动「' + name + '」。\n\n'
                 + '用于服务卡死、点启动一直提示端口被占用的情况。继续？')) return;
    pendingStart[sid] = Date.now();
    toast('正在强制重启…', 4000);
    fetch('/api/services/' + sid + '/restart', { method: 'POST' }).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (res) {
      if (!res.ok) throw new Error(res.d.detail || '强制重启失败');
      toast(name + ' 已重启，PID ' + res.d.pid
            + (res.d.killed ? '（已结束旧进程 ' + res.d.killed + '）' : ''), 5000);
      if (res.d.warning) toast(res.d.warning, 6000);
      setTimeout(load, 1200);
    }).catch(function (e) { delete pendingStart[sid]; toast(e.message, 5000); load(); });
  }

  // 打包并重启：停服 → mvn package → 成功后自动重启；过程与结果都展示在日志弹窗
  function rebuild(sid) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    var label = (s && s.build_label) ? s.build_label : 'mvn package';
    if (!confirm('将停止「' + (s ? s.name : sid) + '」→ 执行 ' + label + ' → 成功后自动重启。\n\n'
                 + '打包期间该服务不可用；打包失败不会自动重启（旧 jar 保留）。\n继续？')) return;
    modalMode = 'log'; modalSid = sid; modalKind = 'build';
    $('logModalTitle').textContent = '打包中 — ' + (s ? s.name : sid);
    $('logBox').textContent = '已提交打包任务，Maven 编译中…（首次可能较慢）';
    $('logModal').style.display = 'flex';
    var poll = setInterval(refreshLog, 2000);
    fetch('/api/services/' + sid + '/build', { method: 'POST' })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        clearInterval(poll);
        if (!res.ok) throw new Error(res.d.detail || '打包请求失败');
        refreshLog();
        if (res.d.ok) {
          toast((s ? s.name : sid) + ' 打包完成并已重启，PID ' + res.d.pid, 5000);
        } else {
          toast('打包未完成（' + (res.d.stage === 'start' ? '启动阶段' : '构建阶段') + '）：'
                + (res.d.detail || '未知') + '，详情见弹窗', 7000);
        }
        load();
      })
      .catch(function (e) { clearInterval(poll); toast(e.message, 6000); load(); });
  }

  // ── Git：拉取 / 切分支 ────────────────────────────

  function gitPanel(sid) {
    gitSid = sid;
    var s = services.filter(function (x) { return x.id === sid; })[0];
    $('gitModalTitle').textContent = '分支 — ' + (s ? s.name : sid);
    $('gitSearch').value = '';
    $('gitDirty').style.display = 'none';
    $('gitList').innerHTML = '<div class="git-empty">读取中…</div>';
    $('gitModal').style.display = 'flex';
    fetchBranches(sid, 0);
  }

  function fetchBranches(sid, doFetch) {
    fetch('/api/services/' + sid + '/git/branches?fetch=' + doFetch).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (res) {
      if (!res.ok) throw new Error(res.d.detail || '读取分支失败');
      gitInfo[sid] = res.d;
      var dirty = $('gitDirty');
      if (res.d.dirty && res.d.dirty.length) {
        dirty.style.display = 'block';
        dirty.textContent = '工作区有 ' + res.d.dirty.length
          + ' 处未提交改动（会被覆盖时 git 自行拒绝，不会丢）：\n' + res.d.dirty.join('\n');
      } else {
        dirty.style.display = 'none';
      }
      gitFilter();
      render();
    }).catch(function (e) {
      $('gitList').innerHTML = '<div class="git-empty">' + esc(e.message) + '</div>';
    });
  }

  function gitFilter() {
    var info = gitInfo[gitSid];
    if (!info) return;
    var kw = ($('gitSearch').value || '').trim().toLowerCase();
    var hit = function (n) { return !kw || String(n).toLowerCase().indexOf(kw) >= 0; };
    var local = info.local.filter(function (b) { return hit(b.name); });
    var remote = info.remote.filter(function (b) { return hit(b.name); });
    var html = '';
    if (local.length) {
      html += '<div class="git-group">本地分支（' + local.length + '）</div>';
      local.forEach(function (b) {
        html += '<div class="git-item' + (b.current ? ' current' : '') + '" data-branch="'
          + esc(b.name) + '"><span class="g-name">' + (b.current ? '● ' : '') + esc(b.name)
          + '</span><span class="g-track">' + esc(b.track || '') + '</span></div>';
      });
    }
    if (remote.length) {
      html += '<div class="git-group">远程分支（' + remote.length + '）</div>';
      remote.forEach(function (b) {
        html += '<div class="git-item" data-branch="' + esc(b.name) + '"><span class="g-name">'
          + esc(b.name) + '</span><span class="g-track">'
          + (b.has_local ? '已有本地' : '将新建本地') + '</span></div>';
      });
    }
    $('gitList').innerHTML = html || '<div class="git-empty">没有匹配的分支</div>';
  }

  function gitReload() {
    if (!gitSid) return;
    $('gitList').innerHTML = '<div class="git-empty">正在 fetch 远程…</div>';
    fetchBranches(gitSid, 1);
  }

  function closeGit() {
    gitSid = null;
    $('gitModal').style.display = 'none';
  }

  function gitPull(sid) {
    if (!confirm('拉取当前分支最新代码（只快进）→ 停服 → 编译 → 重启。\n\n'
                 + '本地有未推送提交时 git 会拒绝；编译期间服务不可用。\n继续？')) return;
    runGitOp(sid, '/git/pull', '拉取');
  }

  function gitCheckout(sid, branch) {
    if (!branch) return;
    if (!confirm('切换到分支「' + branch + '」→ 停服 → 编译 → 重启。\n\n'
                 + '本地改动会被覆盖时 git 会拒绝并说明原因；编译期间服务不可用。\n继续？')) return;
    $('gitModal').style.display = 'none';
    gitSid = null;
    runGitOp(sid, '/git/checkout?branch=' + encodeURIComponent(branch), '切换到 ' + branch);
  }

  // git 操作与打包共用日志弹窗：先看 git 结果，再看编译日志
  function runGitOp(sid, path, label) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    modalMode = 'log'; modalSid = sid; modalKind = 'build';
    $('logModalTitle').textContent = label + ' — ' + (s ? s.name : sid);
    $('logBox').textContent = '已提交：' + label + '，正在执行 git 与编译…';
    $('logModal').style.display = 'flex';
    var poll = setInterval(refreshLog, 2000);
    fetch('/api/services/' + sid + path, { method: 'POST' })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        clearInterval(poll);
        if (!res.ok) throw new Error(res.d.detail || '请求失败');
        if (res.d.stage === 'git') {
          $('logBox').textContent = 'git 拒绝了本次操作（本地改动未被丢弃）：\n\n'
            + (res.d.detail || '(无详情)');
          toast('git 拒绝了本次操作，详见弹窗', 6000);
          load();
          return;
        }
        if (res.d.ok) {
          toast(label + ' 完成并已重启，PID ' + res.d.pid, 5000);
        } else {
          toast(label + ' 未完成（' + (res.d.stage === 'start' ? '启动阶段' : '构建阶段') + '）：'
                + (res.d.detail || '未知') + '，详情见弹窗', 7000);
        }
        refreshLog();
        loadGitInfo(true);
        load();
      })
      .catch(function (e) { clearInterval(poll); toast(e.message, 6000); load(); });
  }

  function claim(sid) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    if (!confirm('接管后 Hub 将管理该进程（端口 ' + (s ? s.port : '?') + ' 的监听进程），可一键停止。\n注意：停止会连同其控制台窗口一起关闭。确认接管？')) return;
    fetch('/api/services/' + sid + '/claim', { method: 'POST' }).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (res) {
      if (!res.ok) throw new Error(res.d.detail || '接管失败');
      toast('已接管 PID ' + res.d.pid);
      load();
    }).catch(function (e) { toast(e.message, 3500); });
  }

  function openFolder(sid) {
    fetch('/api/services/' + sid + '/open_folder', { method: 'POST' })
      .catch(function (e) { toast('打开失败: ' + e.message, 3000); });
  }

  function runCheck(sid) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    fetch('/api/services/' + sid + '/check').then(function (r) { return r.json(); })
      .then(function (d) {
        modalMode = 'check'; modalSid = sid;
        $('logModalTitle').textContent = '依赖自检 — ' + (s ? s.name : sid);
        $('logBox').textContent = d.checks.length
          ? d.checks.map(function (c) {
              return (c.ok ? '✅' : '❌') + ' ' + c.label + '\n    ' + c.detail;
            }).join('\n')
          : '该服务未配置检查项';
        $('logModal').style.display = 'flex';
      }).catch(function () { });
  }

  function exportFL() {
    fetch('/api/hub/export/quickfolder').then(function (r) { return r.json(); })
      .then(function (d) {
        var text = JSON.stringify(d.entries, null, 4);
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            toast('QuickFolderOpen 配置片段已复制到剪贴板');
          }).catch(function () { showExportFallback(text); });
        } else { showExportFallback(text); }
      }).catch(function () { });
  }

  function showExportFallback(text) {
    modalMode = 'check'; modalSid = null;
    $('logModalTitle').textContent = 'QuickFolderOpen 配置片段（手动复制）';
    $('logBox').textContent = text;
    $('logModal').style.display = 'flex';
  }

  function showLog(sid) {
    modalMode = 'log'; modalSid = sid; modalKind = 'run'; logSid = sid;
    var s = services.filter(function (x) { return x.id === sid; })[0];
    $('logModalTitle').textContent = '运行日志 — ' + (s ? s.name : sid);
    $('logModal').style.display = 'flex';
    refreshLog();
  }

  function refreshLog() {
    if (modalMode !== 'log' || !modalSid) return;
    fetch('/api/services/' + modalSid + '/log?kind=' + modalKind + '&tail=300').then(function (r) { return r.json(); })
      .then(function (d) {
        var box = $('logBox');
        box.textContent = d.text || '(暂无日志)';
        box.scrollTop = box.scrollHeight;
      }).catch(function () { });
  }

  function closeLog() {
    modalSid = null; logSid = null;
    $('logModal').style.display = 'none';
  }

  // ── 夜间模式 ──────────────────────────────────────
  function initTheme() {
    var saved = localStorage.getItem('hub-theme');
    var btn = $('themeToggle');
    if (saved === 'dark') {
      document.documentElement.setAttribute('data-theme', 'dark');
      btn.textContent = '☀️';
      btn.title = '切换日间模式';
    }
    btn.addEventListener('click', toggleTheme);
  }

  function toggleTheme() {
    var isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    var btn = $('themeToggle');
    if (isDark) {
      document.documentElement.removeAttribute('data-theme');
      btn.textContent = '🌙';
      btn.title = '切换夜间模式';
      localStorage.setItem('hub-theme', 'light');
    } else {
      document.documentElement.setAttribute('data-theme', 'dark');
      btn.textContent = '☀️';
      btn.title = '切换日间模式';
      localStorage.setItem('hub-theme', 'dark');
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    initTheme();
    // 分支名可能含中文与特殊字符，用 data-branch + 事件委托，避免内联 onclick 拼接
    $('gitList').addEventListener('click', function (e) {
      var item = e.target.closest ? e.target.closest('.git-item') : null;
      if (item && gitSid) gitCheckout(gitSid, item.getAttribute('data-branch'));
    });
    loadHubInfo();
    load();
    timer = setInterval(load, 5000);
  });

  return {
    start: start, stop: stop, forceRestart: forceRestart, rebuild: rebuild, claim: claim, openFolder: openFolder,
    runCheck: runCheck, exportFL: exportFL,
    showLog: showLog, refreshLog: refreshLog, closeLog: closeLog,
    gitPanel: gitPanel, gitFilter: gitFilter, gitReload: gitReload, closeGit: closeGit,
    gitPull: gitPull, gitCheckout: gitCheckout,
  };
})();
