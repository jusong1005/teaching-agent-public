/**
 * Lectio 下载页脚本（平台自动探测 + Gitea / GitHub Releases 实时同步）
 */
(function () {
  'use strict';

  var CFG = window.LECTIO_SITE_CONFIG || {};
  var STORAGE_SOURCE = 'lectio.site.downloadSource';

  var ASSET_KEYS = ['winExe', 'macArmPkg', 'macArmDmg', 'macIntelPkg', 'macIntelDmg'];
  var ASSET_MATCHERS = {
    winExe: function (name) { return /x64-setup\.exe$/i.test(name) || /\.exe$/i.test(name); },
    macArmPkg: function (name) { return /(aarch64|arm64)\.pkg$/i.test(name); },
    macArmDmg: function (name) { return /(aarch64|arm64)\.dmg$/i.test(name); },
    macIntelPkg: function (name) { return /(x64|x86_64)\.pkg$/i.test(name); },
    macIntelDmg: function (name) { return /(x64|x86_64)\.dmg$/i.test(name); },
  };

  var state = {
    detectedOs: 'win',
    macArch: 'arm',
    sources: [],
    activeSourceId: '',
    release: {
      version: (CFG.fallback && CFG.fallback.version) || '0.3.12',
      publishedAt: (CFG.fallback && CFG.fallback.publishedAt) || '2026-12-10',
      synced: false,
      liveAssetsBySource: {},
    },
    changelog: Array.isArray(CFG.changelog) ? CFG.changelog.slice() : [],
    dialogTrigger: null,
    toastTimer: null,
  };

  function trimSlash(url) {
    return String(url || '').replace(/\/+$/, '');
  }

  function cleanVersion(tag) {
    return String(tag || '').trim().replace(/^v/i, '');
  }

  function formatBytes(bytes) {
    if (!bytes || typeof bytes !== 'number' || bytes <= 0) return '';
    var mb = bytes / (1024 * 1024);
    return mb >= 100 ? mb.toFixed(0) + ' MB' : mb.toFixed(1) + ' MB';
  }

  function formatDate(iso) {
    if (!iso) return '';
    var m = String(iso).match(/^(\d{4}-\d{2}-\d{2})/);
    return m ? m[1] : String(iso);
  }

  function showToast(message) {
    var toast = document.getElementById('site-toast');
    var textEl = document.getElementById('site-toast-text');
    if (!toast || !textEl) return;
    textEl.textContent = message;
    toast.hidden = false;
    if (state.toastTimer) window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(function () {
      toast.hidden = true;
    }, 3000);
  }

  function copyToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; }).catch(function () {
        return legacyCopy(text);
      });
    }
    return Promise.resolve(legacyCopy(text));
  }

  function legacyCopy(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return Boolean(ok);
    } catch (e) {
      return false;
    }
  }

  function setLockedButtonState(btn, activeState) {
    if (!btn) return;
    var slots = btn.querySelectorAll('.state-slot');
    for (var i = 0; i < slots.length; i++) {
      slots[i].classList.toggle('is-active', slots[i].getAttribute('data-state') === activeState);
    }
  }

  function flashLockedButton(btn, targetState, durationMs) {
    if (!btn) return;
    setLockedButtonState(btn, targetState);
    if (btn._resetTimer) window.clearTimeout(btn._resetTimer);
    btn._resetTimer = window.setTimeout(function () {
      setLockedButtonState(btn, 'idle');
    }, durationMs || 2000);
  }

  function fetchJsonWithTimeout(url, timeoutMs) {
    var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = null;
    var opts = {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    };
    if (controller) {
      opts.signal = controller.signal;
      timer = window.setTimeout(function () {
        controller.abort();
      }, timeoutMs || 6000);
    }
    return fetch(url, opts)
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .finally(function () {
        if (timer) window.clearTimeout(timer);
      });
  }

  /* --------------------------------------------------------------------------
   * 下载源管理（Gitea 优先，其次本站直链、GitHub 镜像与直连）
   * ------------------------------------------------------------------------ */

  function buildSources() {
    var list = [];

    if (CFG.gitea && CFG.gitea.enabled && trimSlash(CFG.gitea.baseUrl)) {
      var gBase = trimSlash(CFG.gitea.baseUrl);
      var gApi = trimSlash(CFG.gitea.apiBaseUrl) || gBase;
      var gOwner = CFG.gitea.owner || 'jusong1005';
      var gRepo = CFG.gitea.repo || 'lectio';
      list.push({
        id: 'gitea',
        kind: 'gitea',
        label: CFG.gitea.label || 'Gitea 节点',
        baseUrl: gBase,
        apiBaseUrl: gApi,
        owner: gOwner,
        repo: gRepo,
        releasesPageUrl: trimSlash(CFG.gitea.releasesPageUrl) || (gBase + '/' + gOwner + '/' + gRepo + '/releases'),
      });
    }

    if (CFG.selfHosted && CFG.selfHosted.enabled && trimSlash(CFG.selfHosted.baseUrl)) {
      list.push({
        id: 'selfHosted',
        kind: 'selfHosted',
        label: CFG.selfHosted.label || '本站直链',
        baseUrl: trimSlash(CFG.selfHosted.baseUrl),
        releasesPageUrl: '#download',
      });
    }

    if (CFG.github && CFG.github.enabled) {
      var ghOwner = CFG.github.owner || 'jusong1005';
      var ghRepo = CFG.github.repo || 'teaching-agent-public';
      var ghReleases = 'https://github.com/' + ghOwner + '/' + ghRepo + '/releases';
      if (CFG.github.enableMirror && CFG.github.mirrorPrefix) {
        list.push({
          id: 'github-mirror',
          kind: 'github-mirror',
          label: CFG.github.mirrorLabel || '国内镜像加速',
          owner: ghOwner,
          repo: ghRepo,
          mirrorPrefix: CFG.github.mirrorPrefix,
          releasesPageUrl: ghReleases,
        });
      }
      list.push({
        id: 'github-direct',
        kind: 'github-direct',
        label: CFG.github.directLabel || 'GitHub 直连',
        owner: ghOwner,
        repo: ghRepo,
        releasesPageUrl: ghReleases,
      });
    }

    return list;
  }

  function getSourceSignature() {
    return state.sources.map(function (s) { return s.id + ':' + (s.baseUrl || ''); }).join('|');
  }

  function getActiveSource() {
    for (var i = 0; i < state.sources.length; i++) {
      if (state.sources[i].id === state.activeSourceId) return state.sources[i];
    }
    return state.sources[0] || null;
  }

  function resolveAssetInfo(assetKey, source) {
    var ver = state.release.version;
    var tag = 'v' + ver;
    var fbAsset = (CFG.fallback && CFG.fallback.assets && CFG.fallback.assets[assetKey]) || {
      template: 'Lectio_{version}.bin',
      fallbackSize: '',
      label: assetKey,
    };
    var fallbackName = fbAsset.template.replace(/\{version\}/g, ver);

    var liveMap = source && state.release.liveAssetsBySource[source.id];
    var liveAsset = liveMap && liveMap[assetKey];
    var fileName = (liveAsset && liveAsset.name) || fallbackName;
    var sizeText = (liveAsset && liveAsset.sizeText) || fbAsset.fallbackSize;
    var url = '';

    if (liveAsset && liveAsset.url) {
      url = liveAsset.url;
    } else if (source) {
      if (source.kind === 'gitea') {
        url = source.baseUrl + '/' + source.owner + '/' + source.repo + '/releases/download/' + tag + '/' + encodeURIComponent(fileName);
      } else if (source.kind === 'selfHosted') {
        url = source.baseUrl + '/' + tag + '/' + encodeURIComponent(fileName);
      } else if (source.kind === 'github-mirror') {
        var rawGh = 'https://github.com/' + source.owner + '/' + source.repo + '/releases/download/' + tag + '/' + encodeURIComponent(fileName);
        url = source.mirrorPrefix + rawGh;
      } else if (source.kind === 'github-direct') {
        url = 'https://github.com/' + source.owner + '/' + source.repo + '/releases/download/' + tag + '/' + encodeURIComponent(fileName);
      }
    }

    return {
      key: assetKey,
      label: fbAsset.label,
      name: fileName,
      sizeText: sizeText,
      url: url || '#download',
    };
  }

  /* --------------------------------------------------------------------------
   * 系统自动探测
   * ------------------------------------------------------------------------ */

  function detectEnvironmentSync() {
    var ua = (navigator.userAgent || '').toLowerCase();
    var plat = (navigator.platform || '').toLowerCase();

    if (/android|iphone|ipad|ipod|harmonyos|mobile/.test(ua)) {
      return { os: 'win', macArch: 'arm' };
    }
    if (ua.indexOf('mac') !== -1 || plat.indexOf('mac') !== -1) {
      var arch = 'arm';
      try {
        var canvas = document.createElement('canvas');
        var gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');
        if (gl) {
          var dbg = gl.getExtension('WEBGL_debug_renderer_info');
          var renderer = dbg ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || '') : '';
          if (/intel/i.test(renderer) && !/apple/i.test(renderer)) arch = 'intel';
        }
      } catch (e) {}
      return { os: 'mac', macArch: arch };
    }
    return { os: 'win', macArch: 'arm' };
  }

  function refineEnvironmentAsync() {
    if (!navigator.userAgentData || !navigator.userAgentData.getHighEntropyValues) return;
    navigator.userAgentData
      .getHighEntropyValues(['platform', 'architecture'])
      .then(function (data) {
        var p = String(data.platform || '').toLowerCase();
        var arch = String(data.architecture || '').toLowerCase();
        var nextOs = p.indexOf('mac') !== -1 ? 'mac' : 'win';
        var nextMacArch = arch === 'x86' ? 'intel' : 'arm';
        if (nextOs !== state.detectedOs || (nextOs === 'mac' && nextMacArch !== state.macArch)) {
          state.detectedOs = nextOs;
          if (nextOs === 'mac') state.macArch = nextMacArch;
          renderAllDownloadBindings();
        }
      })
      .catch(function () {});
  }

  /* --------------------------------------------------------------------------
   * Gitea / GitHub 发行版实时同步
   * ------------------------------------------------------------------------ */

  function mapReleaseAssets(rawAssets, urlTransform) {
    var mapped = {};
    if (!Array.isArray(rawAssets)) return mapped;
    for (var i = 0; i < rawAssets.length; i++) {
      var item = rawAssets[i];
      if (!item || !item.name) continue;
      for (var k = 0; k < ASSET_KEYS.length; k++) {
        var key = ASSET_KEYS[k];
        if (!mapped[key] && ASSET_MATCHERS[key](item.name)) {
          var rawUrl = item.browser_download_url || '';
          mapped[key] = {
            name: item.name,
            sizeText: formatBytes(item.size),
            url: urlTransform ? urlTransform(rawUrl) : rawUrl,
          };
        }
      }
    }
    return mapped;
  }

  function mergeLiveChangelog(version, date, name, body) {
    var verClean = cleanVersion(version);
    if (!verClean) return;
    for (var i = 0; i < state.changelog.length; i++) {
      if (cleanVersion(state.changelog[i].version) === verClean) return;
    }
    var summary = (name && name.replace(/^Lectio\s*v?[\d.]+\s*[-·:]?\s*/i, '').trim()) || '';
    if (!summary && body) {
      var first = String(body).split(/\r?\n/).find(function (l) { return l.trim().length > 4; });
      summary = first ? first.replace(/^[-*#•\s]+/, '').replace(/\*\*(.+?)\*\*/g, '$1').trim() : '';
    }
    state.changelog.unshift({
      version: verClean,
      date: formatDate(date) || '',
      summary: summary || ('Lectio v' + verClean + ' 正式发布'),
    });
  }

  function syncFromGitea(source) {
    var relPath = '/api/v1/repos/' + source.owner + '/' + source.repo + '/releases?draft=false&pre-release=false&limit=1';
    var primaryUrl = source.apiBaseUrl + relPath;
    var directUrl = source.baseUrl + relPath;

    var req = fetchJsonWithTimeout(primaryUrl, 6000);
    if (source.apiBaseUrl && source.apiBaseUrl !== source.baseUrl) {
      req = req.catch(function () {
        return fetchJsonWithTimeout(directUrl, 6000);
      });
    }

    return req.then(function (list) {
      var data = Array.isArray(list) ? list[0] : list;
      var ver = cleanVersion(data && (data.tag_name || data.name));
      if (!ver) throw new Error('Gitea 暂无已发布的 Release');
      var mapped = mapReleaseAssets(data.assets);
      if (!Object.keys(mapped).length) throw new Error('Gitea Release 暂无安装包附件');
      state.release.version = ver;
      state.release.publishedAt = formatDate(data.published_at || data.created_at) || state.release.publishedAt;
      state.release.synced = true;
      if (data.html_url) source.releasesPageUrl = data.html_url;
      state.release.liveAssetsBySource[source.id] = mapped;
      mergeLiveChangelog(ver, data.published_at, data.name, data.body);
      return { ok: true, version: ver };
    });
  }

  function syncFromGithub(source) {
    var apiUrl = 'https://api.github.com/repos/' + source.owner + '/' + source.repo + '/releases/latest';
    return fetchJsonWithTimeout(apiUrl, 5500)
      .then(function (data) {
        var ver = cleanVersion(data && data.tag_name);
        if (!ver) throw new Error('invalid github release');
        state.release.version = ver;
        state.release.publishedAt = formatDate(data.published_at) || state.release.publishedAt;
        state.release.synced = true;
        state.release.liveAssetsBySource['github-direct'] = mapReleaseAssets(data.assets);
        state.release.liveAssetsBySource['github-mirror'] = mapReleaseAssets(data.assets, function (rawUrl) {
          return (CFG.github && CFG.github.mirrorPrefix ? CFG.github.mirrorPrefix : '') + rawUrl;
        });
        mergeLiveChangelog(ver, data.published_at, data.name, data.body);
        return { ok: true, version: ver };
      })
      .catch(function () {
        var mirrors = (CFG.github && Array.isArray(CFG.github.manifestMirrors)) ? CFG.github.manifestMirrors : [];
        var idx = 0;
        function tryNext() {
          if (idx >= mirrors.length) return Promise.reject(new Error('all github sources failed'));
          var url = mirrors[idx++];
          return fetchJsonWithTimeout(url, 4500)
            .then(function (mf) {
              var ver = cleanVersion(mf && mf.version);
              if (!ver) throw new Error('missing version');
              state.release.version = ver;
              state.release.publishedAt = formatDate(mf.pub_date) || state.release.publishedAt;
              state.release.synced = true;
              mergeLiveChangelog(ver, mf.pub_date, '', mf.notes);
              return { ok: true, version: ver };
            })
            .catch(tryNext);
        }
        return tryNext();
      });
  }

  function syncLatestRelease(isManual) {
    var source = getActiveSource();
    var refreshBtn = document.getElementById('refresh-release-btn');
    if (refreshBtn && isManual) {
      refreshBtn.disabled = true;
      setLockedButtonState(refreshBtn, 'loading');
    }

    var job;
    if (!source || source.kind === 'selfHosted') job = Promise.resolve({ ok: false });
    else if (source.kind === 'gitea') job = syncFromGitea(source);
    else job = syncFromGithub(source);

    return job
      .then(function (res) {
        if (res && res.ok) {
          renderAllDownloadBindings();
          renderChangelog();
          if (isManual) showToast('已同步最新版本 v' + res.version);
        } else {
          state.release.synced = false;
          renderAllDownloadBindings();
          if (isManual) showToast('当前使用内置清单 v' + state.release.version);
        }
      })
      .catch(function () {
        state.release.synced = false;
        // 首次加载时若默认 Gitea 源尚无 Release 附件，自动无感知降级到备用下载源，避免出现 404 死链
        if (!isManual && source && source.kind === 'gitea' && state.sources.length > 1) {
          var fallbackSrc = state.sources.find(function (s) { return s.id !== source.id; });
          if (fallbackSrc) {
            state.activeSourceId = fallbackSrc.id;
            renderSourceControls();
            renderAllDownloadBindings();
            return syncLatestRelease(false);
          }
        }
        renderAllDownloadBindings();
        if (isManual) showToast('实时接口未响应，继续使用内置清单 v' + state.release.version);
      })
      .finally(function () {
        if (refreshBtn) {
          refreshBtn.disabled = false;
          setLockedButtonState(refreshBtn, 'idle');
        }
      });
  }

  /* --------------------------------------------------------------------------
   * UI 渲染
   * ------------------------------------------------------------------------ */

  function renderSourceControls() {
    var source = getActiveSource();

    var activeNameEl = document.getElementById('active-source-name');
    if (activeNameEl) {
      activeNameEl.textContent = source ? source.label : '未配置';
    }

    var toggleBtn = document.getElementById('source-toggle-btn');
    if (toggleBtn) {
      if (state.sources.length > 1) {
        var nextIdx = 0;
        for (var i = 0; i < state.sources.length; i++) {
          if (state.sources[i].id === state.activeSourceId) {
            nextIdx = (i + 1) % state.sources.length;
            break;
          }
        }
        var nextSrc = state.sources[nextIdx];
        toggleBtn.textContent = '切至 ' + nextSrc.label;
        toggleBtn.dataset.nextSourceId = nextSrc.id;
        toggleBtn.hidden = false;
      } else {
        toggleBtn.hidden = true;
      }
    }

    var wrap = document.getElementById('source-switcher');
    if (!wrap) return;
    wrap.innerHTML = '';

    if (state.sources.length <= 1) {
      wrap.className = 'segmented-single';
      wrap.removeAttribute('role');
      wrap.textContent = '当前线路：' + (source ? source.label : '未配置');
      return;
    }

    wrap.className = 'segmented';
    wrap.setAttribute('role', 'radiogroup');
    state.sources.forEach(function (src) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'seg-btn';
      btn.setAttribute('role', 'radio');
      var checked = src.id === state.activeSourceId;
      btn.setAttribute('aria-checked', String(checked));
      btn.tabIndex = checked ? 0 : -1;
      btn.textContent = src.label;
      btn.dataset.sourceId = src.id;
      btn.addEventListener('click', function () { selectSource(src.id, true); });
      wrap.appendChild(btn);
    });

    bindRadiogroupArrows(wrap, function (btn) {
      if (btn && btn.dataset.sourceId) selectSource(btn.dataset.sourceId, true);
    });
  }

  function selectSource(sourceId, announce) {
    if (state.activeSourceId === sourceId) return;
    state.activeSourceId = sourceId;
    try {
      localStorage.setItem(STORAGE_SOURCE, JSON.stringify({
        sig: getSourceSignature(),
        id: sourceId,
      }));
    } catch (e) {}

    renderSourceControls();
    renderAllDownloadBindings();
    var src = getActiveSource();
    if (announce && src) showToast('已切换下载线路：' + src.label);
    if (src && !state.release.liveAssetsBySource[src.id]) {
      syncLatestRelease(false);
    }
  }

  function renderAllDownloadBindings() {
    var source = getActiveSource();
    var ver = state.release.version;
    var tag = 'v' + ver;
    var isMac = state.detectedOs === 'mac';
    var macPkgKey = state.macArch === 'intel' ? 'macIntelPkg' : 'macArmPkg';

    document.querySelectorAll('[data-bind="version-tag"]').forEach(function (el) {
      el.textContent = tag;
    });

    var dateEl = document.getElementById('release-date-text');
    if (dateEl) {
      dateEl.textContent = state.release.publishedAt || '正式版';
    }

    var statusEl = document.getElementById('release-source-status');
    if (statusEl && source) {
      statusEl.textContent = state.release.synced
        ? '已从 ' + source.label + ' 同步'
        : source.label + '（内置清单）';
    }

    var releasesUrl = (source && source.releasesPageUrl) || '#download';
    ['header-releases-link', 'mobile-releases-link', 'releases-page-link', 'footer-releases-link'].forEach(function (id) {
      var link = document.getElementById(id);
      if (!link) return;
      link.setAttribute('href', releasesUrl);
      if (releasesUrl.indexOf('#') === 0) link.removeAttribute('target');
      else link.setAttribute('target', '_blank');
    });

    var primaryKey = isMac ? macPkgKey : 'winExe';

    ASSET_KEYS.forEach(function (key) {
      var asset = resolveAssetInfo(key, source);
      document.querySelectorAll('[data-asset-link="' + key + '"]').forEach(function (el) {
        el.setAttribute('href', asset.url);
        el.setAttribute('download', asset.name);
        if (el.classList.contains('dl-btn')) {
          el.classList.toggle('is-detected', key === primaryKey);
        }
      });
      document.querySelectorAll('[data-asset-size="' + key + '"]').forEach(function (el) {
        el.textContent = asset.sizeText || '';
      });
      document.querySelectorAll('[data-detected-badge="' + key + '"]').forEach(function (el) {
        el.hidden = key !== primaryKey;
      });
    });

    var primaryAsset = resolveAssetInfo(primaryKey, source);
    var heroBtn = document.getElementById('hero-primary-download');
    var heroLabel = document.getElementById('hero-primary-label');
    var heroSize = document.getElementById('hero-size-hint');

    if (heroLabel) {
      heroLabel.textContent = isMac
        ? (state.macArch === 'intel' ? '下载 macOS (x64) 版' : '下载 macOS (arm64) 版')
        : '下载 Windows 版';
    }
    if (heroSize) heroSize.textContent = primaryAsset.sizeText || '桌面安装包';
    if (heroBtn) {
      heroBtn.setAttribute('href', primaryAsset.url);
      heroBtn.setAttribute('download', primaryAsset.name);
    }

    renderAllAssetsTable(source);
  }

  function renderAllAssetsTable(source) {
    var tbody = document.getElementById('all-assets-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    var rows = [
      { key: 'winExe', platform: 'Windows (.exe)' },
      { key: 'macArmPkg', platform: 'macOS (arm64) .pkg' },
      { key: 'macArmDmg', platform: 'macOS (arm64) .dmg' },
      { key: 'macIntelPkg', platform: 'macOS (x64) .pkg' },
      { key: 'macIntelDmg', platform: 'macOS (x64) .dmg' },
    ];

    rows.forEach(function (row) {
      var asset = resolveAssetInfo(row.key, source);
      var tr = document.createElement('tr');

      var tdPlat = document.createElement('td');
      tdPlat.textContent = row.platform;

      var tdName = document.createElement('td');
      var code = document.createElement('code');
      code.textContent = asset.name;
      tdName.appendChild(code);

      var tdSize = document.createElement('td');
      tdSize.className = 'mono';
      tdSize.textContent = asset.sizeText || '—';

      var tdAct = document.createElement('td');
      var wrap = document.createElement('div');
      wrap.className = 'table-actions';

      var dl = document.createElement('a');
      dl.className = 'inline-action';
      dl.href = asset.url;
      dl.setAttribute('download', asset.name);
      dl.textContent = '下载';

      var cp = document.createElement('button');
      cp.type = 'button';
      cp.className = 'inline-action';
      cp.textContent = '复制链接';
      cp.addEventListener('click', function () {
        copyToClipboard(asset.url).then(function (ok) {
          showToast(ok ? '已复制 ' + asset.name + ' 下载链接' : '复制失败，请右键复制链接');
        });
      });

      wrap.appendChild(dl);
      wrap.appendChild(cp);
      tdAct.appendChild(wrap);

      tr.appendChild(tdPlat);
      tr.appendChild(tdName);
      tr.appendChild(tdSize);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    });
  }

  function renderChangelog() {
    var listEl = document.getElementById('changelog-list');
    if (!listEl) return;
    listEl.innerHTML = '';

    state.changelog.slice(0, 4).forEach(function (entry) {
      var row = document.createElement('div');
      row.className = 'cl-row';

      var ver = document.createElement('span');
      ver.className = 'cl-ver mono';
      ver.textContent = 'v' + cleanVersion(entry.version);

      var summary = document.createElement('span');
      summary.textContent = entry.summary || '';

      row.appendChild(ver);
      row.appendChild(summary);
      listEl.appendChild(row);
    });
  }

  function bindRadiogroupArrows(groupEl, onSelect) {
    if (!groupEl) return;
    groupEl.addEventListener('keydown', function (e) {
      var items = Array.prototype.slice.call(groupEl.querySelectorAll('[role="radio"]'));
      if (!items.length) return;
      var cur = items.indexOf(document.activeElement);
      if (cur === -1) return;
      var next = -1;
      if (e.key === 'ArrowRight' || e.key === 'ArrowDown') next = (cur + 1) % items.length;
      else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') next = (cur - 1 + items.length) % items.length;
      else if (e.key === 'Home') next = 0;
      else if (e.key === 'End') next = items.length - 1;
      if (next !== -1) {
        e.preventDefault();
        items[next].focus();
        onSelect(items[next]);
      }
    });
  }

  function initFilesDialog() {
    var dialog = document.getElementById('all-files-dialog');
    var openBtn = document.getElementById('open-all-files-btn');
    var closeBtn = document.getElementById('close-files-dialog');
    if (!dialog || !openBtn) return;

    function close() {
      if (dialog.open) dialog.close();
      if (state.dialogTrigger && typeof state.dialogTrigger.focus === 'function') {
        state.dialogTrigger.focus();
      }
      state.dialogTrigger = null;
    }

    openBtn.addEventListener('click', function () {
      state.dialogTrigger = openBtn;
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
      if (closeBtn) closeBtn.focus();
    });

    if (closeBtn) closeBtn.addEventListener('click', close);

    dialog.addEventListener('click', function (e) {
      if (e.target === dialog) close();
    });

    dialog.addEventListener('cancel', function () {
      if (state.dialogTrigger && typeof state.dialogTrigger.focus === 'function') {
        var t = state.dialogTrigger;
        state.dialogTrigger = null;
        window.setTimeout(function () { t.focus(); }, 0);
      }
    });
  }

  function initCopyCommand() {
    var copyBtn = document.getElementById('copy-mac-cmd-btn');
    var cmdEl = document.getElementById('mac-xattr-cmd');
    if (!copyBtn || !cmdEl) return;
    copyBtn.addEventListener('click', function () {
      copyToClipboard(cmdEl.textContent.trim()).then(function (ok) {
        if (ok) {
          flashLockedButton(copyBtn, 'copied', 2000);
          showToast('已复制 macOS 放行命令');
        } else {
          showToast('复制失败，请手动选中命令复制');
        }
      });
    });
  }

  function initMobileNav() {
    var btn = document.getElementById('mobile-menu-toggle');
    var nav = document.getElementById('mobile-nav');
    if (!btn || !nav) return;

    function closeNav() {
      nav.hidden = true;
      btn.setAttribute('aria-expanded', 'false');
    }

    btn.addEventListener('click', function () {
      var open = nav.hidden;
      nav.hidden = !open;
      btn.setAttribute('aria-expanded', String(open));
    });

    nav.addEventListener('click', function (e) {
      if (e.target.closest('a')) closeNav();
    });

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !nav.hidden) {
        closeNav();
        btn.focus();
      }
    });
  }

  function init() {
    if (CFG.site && CFG.site.footerNote) {
      var fn = document.getElementById('footer-note');
      if (fn) fn.textContent = CFG.site.footerNote;
    }

    state.sources = buildSources();
    var savedSource = '';
    try {
      var raw = localStorage.getItem(STORAGE_SOURCE) || '';
      if (raw && raw.charAt(0) === '{') {
        var parsed = JSON.parse(raw);
        if (parsed && parsed.sig === getSourceSignature()) savedSource = parsed.id || '';
      }
    } catch (e) {}

    var hasSaved = state.sources.some(function (s) { return s.id === savedSource; });
    state.activeSourceId = hasSaved ? savedSource : (state.sources[0] ? state.sources[0].id : '');

    var env = detectEnvironmentSync();
    state.detectedOs = env.os;
    state.macArch = env.macArch;

    initMobileNav();
    initFilesDialog();
    initCopyCommand();

    var toggleBtn = document.getElementById('source-toggle-btn');
    if (toggleBtn) {
      toggleBtn.addEventListener('click', function () {
        var nextId = toggleBtn.dataset.nextSourceId;
        if (nextId) selectSource(nextId, true);
      });
    }

    var jumpMacBtn = document.getElementById('jump-mac-unlock');
    if (jumpMacBtn) {
      jumpMacBtn.addEventListener('click', function () {
        var sec = document.getElementById('faq-security');
        if (sec) {
          sec.open = true;
          sec.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
      });
    }

    renderSourceControls();
    renderAllDownloadBindings();
    renderChangelog();

    var refreshBtn = document.getElementById('refresh-release-btn');
    if (refreshBtn) {
      refreshBtn.addEventListener('click', function () {
        syncLatestRelease(true);
      });
    }

    refineEnvironmentAsync();
    syncLatestRelease(false);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
