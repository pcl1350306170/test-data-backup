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
  var categories = [];     // services.json 里的分组定义
  var groupEls = [];       // 渲染后的分区元素，供滚动高亮用
  var lastSig = '';        // 状态签名，未变化就不重建 DOM
  var animated = false;    // 入场动画只播一次

  var STATUS_LABELS = {
    running: 'RUNNING',
    external: 'EXTERNAL',
    unresponsive: 'STALLED',
    stopped: 'OFFLINE',
  };
  // 卡片左侧状态色条与指示灯共用一套色
  var STATUS_COLOR = {
    running: 'var(--green)',
    external: 'var(--amber)',
    unresponsive: 'var(--red)',
    stopped: 'var(--dim)',
  };

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // layer 弹层内容按 HTML 渲染，纯文本先转义并把换行变成 <br>
  function _layerText(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/\n/g, '<br>');
  }

  function toast(msg, ms) {
    layer.msg(_layerText(msg), { time: ms || 2500 });
  }

  // 确认框：点「确定」后执行 ok，取消/关闭不做任何事
  function askConfirm(msg, ok) {
    layer.confirm(_layerText(msg), { title: '确认', icon: 3, btn: ['确定', '取消'] }, function (idx) {
      layer.close(idx); ok();
    });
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
    if (m < 1) return '<1m';
    if (m < 60) return m + 'm';
    return Math.floor(m / 60) + 'h' + (m % 60 ? ' ' + (m % 60) + 'm' : '');
  }

  function pad2(n) { return (n < 10 ? '0' : '') + n; }

  function setText(id, v) { var el = $(id); if (el) el.textContent = v; }

  function loadHubInfo() {
    fetch('/api/hub/info').then(function (r) { return r.json(); }).then(function (d) {
      lanIps = d.lan_ips || [];
      var el = $('hubAddr');
      if (lanIps.length) {
        var url = 'http://' + lanIps[0] + ':' + d.port;
        el.innerHTML = '// LAN<br><a href="' + url + '" target="_blank">' + url + '</a>';
      }
    }).catch(function () { });
  }

  function load() {
    fetch('/api/services').then(function (r) { return r.json(); }).then(function (d) {
      services = d.services || [];
      categories = d.categories || [];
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
      // 5 秒轮询里状态大多没变，签名一致就不重建 DOM，避免卡片反复闪
      var sig = services.map(function (s) {
        return s.id + s.status + s.pid + s.started_at + (s.building ? 1 : 0);
      }).join('|') + '#' + categories.length;
      if (sig !== lastSig) { lastSig = sig; render(); }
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

  // 按 category 分区渲染；未写分类的服务落到最后的「未分组」
  function render() {
    var order = [];
    var buckets = {};
    categories.forEach(function (c) { buckets[c.id] = []; order.push(c); });
    services.forEach(function (s) {
      var cid = s.category || '_other';
      if (!buckets[cid]) {
        buckets[cid] = [];
        order.push({ id: cid, name: '未分组', icon: '🗃', accent: 'var(--muted)' });
      }
      buckets[cid].push(s);
    });

    var html = '';
    order.forEach(function (cat, i) {
      var list = buckets[cat.id];
      if (!list.length) return;
      html += '<section class="group" id="g-' + cat.id + '" style="--gc:'
        + (cat.accent || 'var(--accent)') + '">';
      html += '<div class="group-head"><span class="gh-no">' + pad2(i + 1) + '</span>'
        + '<span class="gh-icon">' + (cat.icon || '🗂') + '</span>'
        + '<span class="gh-name">' + esc(cat.name) + '</span>'
        + '<span class="gh-line"></span>'
        + '<span class="gh-cnt">' + onCount(list) + '</span></div>';
      html += '<div class="card-grid">';
      list.forEach(function (s, j) { html += cardHtml(s, j); });
      html += '</div></section>';
    });

    $('groupWrap').innerHTML = html || '<div class="group"><div class="svc-desc">注册表为空</div></div>';
    renderNav(order, buckets);
    renderSummary();
    collectGroupEls();
    animated = true;
  }

  function onCount(list) {
    var on = list.filter(function (s) {
      return s.status === 'running' || s.status === 'external';
    }).length;
    return (on ? '<b>' + on + '</b>/' : '0/') + list.length + ' ONLINE';
  }

  function cardHtml(s, idx) {
    var html = '';
    html += '<div class="svc-card' + (animated ? ' no-anim' : '') + '" style="--sc:'
      + (STATUS_COLOR[s.status] || 'var(--dim)') + ';animation-delay:' + (idx * 45) + 'ms">';
    html += '<div class="svc-head"><span class="svc-icon">' + s.icon + '</span>'
      + '<span class="svc-name">' + esc(s.name) + '</span>'
      + '<span class="status-chip ' + s.status + '"><span class="led"></span>'
      + (STATUS_LABELS[s.status] || s.status) + '</span></div>';
    html += '<div class="svc-desc">' + esc(s.desc) + '</div>';

    // 读数行：端口 / 进程 / 运行时长
    html += '<div class="svc-readout"><span><i>PORT</i> <b>' + s.port + '</b></span>';
    if (s.pid) html += '<span><i>PID</i> <b>' + s.pid + '</b></span>';
    if (s.started_at) {
      var up = fmtUptime(s.started_at);
      html += '<span><i>' + (s.claimed ? 'CLAIMED' : 'UPTIME') + '</i> <b>'
        + esc(up || s.started_at) + '</b></span>';
    }
    html += '</div>';
    html += '<div class="svc-path">' + esc(s.path) + '</div>';

    if (s.has_git) {
      var gi = gitInfo[s.id];
      html += '<div class="svc-git">';
      html += '<span class="git-branch">⑂ '
        + (gi && gi.current ? '<b>' + esc(gi.current) + '</b>' : 'BRANCH') + '</span>';
      if (gi && gi.dirty && gi.dirty.length) {
        html += '<span class="git-dirty-tag" title="工作区有未提交改动">✎ '
          + gi.dirty.length + ' DIRTY</span>';
      }
      html += '<button class="btn" onclick="Hub.gitPanel(\'' + s.id + '\')">⑂ BRANCH</button>';
      html += '<button class="btn"' + (s.building ? ' disabled' : '')
        + ' onclick="Hub.gitPull(\'' + s.id + '\')">⬇ PULL</button>';
      html += '</div>';
    }

    html += '<div class="svc-actions">';
    if (s.has_build) {
      html += '<button class="btn"' + (s.building ? ' disabled' : '')
        + ' onclick="Hub.rebuild(\'' + s.id + '\')" title="' + esc(s.build_label || '打包') + '">'
        + (s.building ? '⏳ BUILDING' : '⬡ BUILD') + '</button>';
    }
    if (s.status === 'stopped') {
      html += '<button class="btn btn-primary" onclick="Hub.start(\'' + s.id + '\')">▶ START</button>';
    } else {
      html += '<a class="btn btn-primary" href="' + svcUrl(s) + '" target="_blank">↗ OPEN</a>';
      if (s.status === 'running') {
        html += '<button class="btn btn-danger" onclick="Hub.stop(\'' + s.id + '\')">■ STOP</button>';
        html += '<button class="btn" onclick="Hub.showLog(\'' + s.id + '\')">≡ LOG</button>';
      } else if (s.status === 'external') {
        html += '<button class="btn" onclick="Hub.claim(\'' + s.id + '\')">◎ CLAIM</button>';
      } else if (s.status === 'unresponsive') {
        html += '<button class="btn btn-primary" onclick="Hub.forceRestart(\'' + s.id + '\')">⟳ RESTART</button>';
        html += '<button class="btn btn-danger" onclick="Hub.stop(\'' + s.id + '\')">■ KILL</button>';
      }
    }
    html += '<button class="btn" onclick="Hub.runCheck(\'' + s.id + '\')">⚙ CHECK</button>';
    if (isLocal()) html += '<button class="btn" onclick="Hub.openFolder(\'' + s.id + '\')">⌥ DIR</button>';
    html += '</div></div>';
    return html;
  }

  function renderNav(order, buckets) {
    var html = '<div class="nav-cap">// CATEGORIES</div>';
    order.forEach(function (cat, i) {
      var list = buckets[cat.id];
      if (!list.length) return;
      var on = list.filter(function (s) {
        return s.status === 'running' || s.status === 'external';
      }).length;
      html += '<div class="nav-item" data-target="g-' + cat.id + '" style="--nc:'
        + (cat.accent || 'var(--accent)') + '">'
        + '<span class="nav-no">' + pad2(i + 1) + '</span>'
        + '<span class="nav-ic">' + (cat.icon || '🗂') + '</span>'
        + '<span class="nav-name">' + esc(cat.name) + '</span>'
        + '<span class="nav-cnt' + (on ? ' has-on' : '') + '">' + on + '/' + list.length + '</span></div>';
    });
    $('sideNav').innerHTML = html;
  }

  function renderSummary() {
    var n = function (st) {
      return services.filter(function (s) { return s.status === st; }).length;
    };
    var online = n('running') + n('external');
    setText('sumTotal', services.length);
    setText('sumOn', online);
    setText('sumExt', n('external'));
    setText('sumDead', n('unresponsive'));
    setText('topOn', online);
    setText('topTotal', services.length);
  }

  function collectGroupEls() {
    groupEls = [].slice.call(document.querySelectorAll('.group'));
    spy();
  }

  // 滞动时高亮当前分区；触底时补选最后一组，避免短页卡在高亮不上
  function spy() {
    if (!groupEls.length) return;
    var y = window.scrollY + 110;
    var cur = groupEls[0].id;
    groupEls.forEach(function (el) {
      if (el.getBoundingClientRect().top + window.scrollY <= y) cur = el.id;
    });
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 40) {
      cur = groupEls[groupEls.length - 1].id;
    }
    var items = document.querySelectorAll('.nav-item');
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle('active', items[i].getAttribute('data-target') === cur);
    }
  }

  function onNavClick(e) {
    var it = e.target.closest ? e.target.closest('.nav-item') : null;
    if (!it) return;
    var el = document.getElementById(it.getAttribute('data-target'));
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function tickClock() {
    var d = new Date();
    setText('topClock', pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds()));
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
          askConfirm(msg, function () { pendingStart[sid] = Date.now(); doStart(sid, true); });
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
    askConfirm('确定停止该服务？未保存的任务会中断。', function () {
      fetch('/api/services/' + sid + '/stop', { method: 'POST' }).then(function (r) {
        return r.json().then(function (d) { return { ok: r.ok, d: d }; });
      }).then(function (res) {
        if (!res.ok) throw new Error(res.d.detail || '停止失败');
        setTimeout(load, 1200);
      }).catch(function (e) { toast(e.message, 3500); load(); });
    });
  }

  // 强制重启：按端口反查真实占用者杀掉再启动，用于"端口被占但服务不应答"
  function forceRestart(sid) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    var name = s ? s.name : sid;
    var port = s ? s.port : '?';
    askConfirm('将结束占用端口 ' + port + ' 的进程，然后重新启动「' + name + '」。\n\n'
               + '用于服务卡死、点启动一直提示端口被占用的情况。继续？', function () {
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
    });
  }

  // 打包并重启：停服 → mvn package → 成功后自动重启；过程与结果都展示在日志弹窗
  function rebuild(sid) {
    var s = services.filter(function (x) { return x.id === sid; })[0];
    var label = (s && s.build_label) ? s.build_label : 'mvn package';
    askConfirm('将停止「' + (s ? s.name : sid) + '」→ 执行 ' + label + ' → 成功后自动重启。\n\n'
               + '打包期间该服务不可用；打包失败不会自动重启（旧 jar 保留）。\n继续？', function () {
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
    });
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
    askConfirm('拉取当前分支最新代码（只快进）→ 停服 → 编译 → 重启。\n\n'
               + '本地有未推送提交时 git 会拒绝；编译期间服务不可用。\n继续？', function () {
      runGitOp(sid, '/git/pull', '拉取');
    });
  }

  function gitCheckout(sid, branch) {
    if (!branch) return;
    askConfirm('切换到分支「' + branch + '」→ 停服 → 编译 → 重启。\n\n'
               + '本地改动会被覆盖时 git 会拒绝并说明原因；编译期间服务不可用。\n继续？', function () {
      $('gitModal').style.display = 'none';
      gitSid = null;
      runGitOp(sid, '/git/checkout?branch=' + encodeURIComponent(branch), '切换到 ' + branch);
    });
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
    askConfirm('接管后 Hub 将管理该进程（端口 ' + (s ? s.port : '?') + ' 的监听进程），可一键停止。\n注意：停止会连同其控制台窗口一起关闭。确认接管？', function () {
      fetch('/api/services/' + sid + '/claim', { method: 'POST' }).then(function (r) {
        return r.json().then(function (d) { return { ok: r.ok, d: d }; });
      }).then(function (res) {
        if (!res.ok) throw new Error(res.d.detail || '接管失败');
        toast('已接管 PID ' + res.d.pid);
        load();
      }).catch(function (e) { toast(e.message, 3500); });
    });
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

  // ── 主题：深色为默认 ────────────────────────────
  function initTheme() {
    applyTheme(localStorage.getItem('hub-theme') === 'light');
    $('themeToggle').addEventListener('click', function () {
      var light = document.documentElement.getAttribute('data-theme') === 'light';
      applyTheme(!light);
      localStorage.setItem('hub-theme', !light ? 'light' : 'dark');
    });
  }

  function applyTheme(light) {
    if (light) document.documentElement.setAttribute('data-theme', 'light');
    else document.documentElement.removeAttribute('data-theme');
    var btn = $('themeToggle');
    btn.textContent = light ? '🌙' : '☀️';
    btn.title = light ? '切换到深色' : '切换到浅色';
  }

  document.addEventListener('DOMContentLoaded', function () {
    initTheme();
    // 分支名可能含中文与特殊字符，用 data-branch + 事件委托，避免内联 onclick 拼接
    $('gitList').addEventListener('click', function (e) {
      var item = e.target.closest ? e.target.closest('.git-item') : null;
      if (item && gitSid) gitCheckout(gitSid, item.getAttribute('data-branch'));
    });
    $('sideNav').addEventListener('click', onNavClick);
    var raf = null;
    window.addEventListener('scroll', function () {
      if (raf) return;
      raf = requestAnimationFrame(function () { raf = null; spy(); });
    });
    window.addEventListener('resize', spy);
    tickClock();
    setInterval(tickClock, 1000);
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
