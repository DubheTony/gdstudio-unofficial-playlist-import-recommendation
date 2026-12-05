// ==UserScript==
// @name         GD音乐台本地歌单导入
// @namespace    https://music.gdstudio.xyz/local-playlists
// @version      0.3.1
// @description  导入 GD Studio 匹配结果或 Embeat 推荐 JSON，在当前浏览器管理本地歌单
// @match        https://music.gdstudio.xyz/*
// @match        https://music.gdstudio.org/*
// @run-at       document-idle
// @grant        none
// @noframes
// ==/UserScript==

(function () {
  'use strict';

  var STORAGE_KEY = 'gdr_local_playlists_v1';
  var FORMAT = 'gd-local-playlists-v1';
  var LEGACY_EMBEAT_FORMAT = 'gd-embeat-playlist-v1';
  var GD_MATCH_FORMAT = 'gd-studio-match-v1';
  var GD_STUDIO_SOURCES = ['netease', 'migu', 'kuwo', 'tencent', 'tidal', 'qobuz', 'joox', 'bilibili', 'apple', 'ytmusic', 'spotify', 'embeat'];
  var MAX_FILE_BYTES = 2 * 1024 * 1024;
  var MAX_ITEMS = 200;
  var MAX_LISTS = 20;
  var UNDO_MS = 10000;
  var noticeTimer = null;
  var panel = null;
  var preview = null;
  var error = '';

  function $(selector, root) { return (root || document).querySelector(selector); }

  function validName(name) {
    name = String(name || '').trim().replace(/\s+/g, ' ');
    if (!name || name.length > 60 || /[<>\x00-\x1f]/.test(name)) {
      throw new Error('歌单名须为 1～60 字，不能包含尖括号或控制字符');
    }
    return name;
  }

  function text(value, field, required) {
    if (Array.isArray(value)) value = value.join(', ');
    if (value == null && !required) return '';
    if (typeof value !== 'string') throw new Error(field + ' 不是文本');
    value = value.trim().replace(/\s+/g, ' ');
    if (required && !value) throw new Error(field + ' 为空');
    if (value.length > 300 || /[<>\x00-\x1f]/.test(value)) throw new Error(field + ' 含不支持的字符');
    return value;
  }

  function playbackIsrc(value) {
    var code = typeof value === 'string' ? value.trim().toUpperCase() : '';
    return /^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$/.test(code) ? code : '';
  }

  function playbackDuration(value) {
    if (typeof value !== 'number' && typeof value !== 'string') return 0;
    var seconds = Number(value);
    return Number.isFinite(seconds) && seconds >= 1 && seconds <= 86400 ? seconds : 0;
  }

  function normalizeItem(row) {
    if (!row || typeof row !== 'object' || Array.isArray(row)) {
      throw new Error('歌曲条目格式错误');
    }
    var source = text(row.source, '音乐源', true).toLowerCase();
    var id = String(row.id || '').trim();
    var embeat = source === 'embeat';
    if (embeat && !/^[A-Za-z0-9]{22}$/.test(id)) throw new Error('Spotify 歌曲 ID 格式错误');
    if (!GD_STUDIO_SOURCES.includes(source)) throw new Error('不支持的音乐源：' + source);
    if (!/^[A-Za-z0-9_-]{1,128}$/.test(id)) throw new Error('GD Studio 曲目 ID 格式错误');
    function ref(value, field) {
      return embeat || value == null || value === '' ? id : text(String(value), field, true);
    }
    var metadata = row.extra_data && typeof row.extra_data === 'object' && !Array.isArray(row.extra_data)
      ? row.extra_data : {};
    var item = {
      id: id,
      name: text(row.name, '歌名', true),
      artist: text(row.artist, '歌手', true),
      album: text(row.album, '专辑', false),
      source: source,
      url_id: ref(row.url_id, '播放 ID'),
      pic_id: ref(row.pic_id, '封面 ID'),
      lyric_id: ref(row.lyric_id, '歌词 ID'),
      isrc: playbackIsrc(row.isrc) || playbackIsrc(metadata.isrc),
      pic: null,
      url: null
    };
    // GD 的自动换源读取曲目顶层的 isrc 和 duration（秒），不是 extra_data。
    var nestedDuration = playbackDuration(metadata.duration);
    var duration = playbackDuration(row.duration) || nestedDuration;
    if (duration) item.duration = Math.floor(duration);
    if (!embeat) {
      var extra = {};
      if (nestedDuration) extra.duration = nestedDuration;
      if (typeof metadata.is_available === 'boolean') extra.is_available = metadata.is_available;
      if (typeof metadata.release_date === 'string') extra.release_date = text(metadata.release_date, '发行日期', false);
      if (Object.keys(extra).length) item.extra_data = extra;
    }
    return item;
  }

  function readStore(keepRaw, raw) {
    if (raw === undefined) raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { format: FORMAT, lists: [] };
    var store = JSON.parse(raw);
    if (!store || [FORMAT, LEGACY_EMBEAT_FORMAT].indexOf(store.format) === -1 || !Array.isArray(store.lists) || store.lists.length > MAX_LISTS) {
      throw new Error('本地歌单数据格式异常；为防丢失，已停止写入');
    }
    store.lists.forEach(function (list) {
      if (!list || !/^[a-z0-9-]{1,60}$/.test(list.id) || !Array.isArray(list.items) || list.items.length > MAX_ITEMS) {
        throw new Error('已有歌单数据异常；为防丢失，已停止写入');
      }
      validName(list.name);
      var items = list.items.map(normalizeItem);
      if (!keepRaw) list.items = items;
    });
    // 编辑时保留未触及的字段和旧格式；常规读取仍返回规范化后的数据。
    if (!keepRaw) store.format = FORMAT;
    return store;
  }

  function withStoreWrite(write) {
    var locks = window.navigator && window.navigator.locks;
    return locks && typeof locks.request === 'function' ? locks.request(STORAGE_KEY, write) : write();
  }

  function trackKey(item) {
    return String(item.source).trim().toLowerCase() + ':' + String(item.id).trim();
  }

  function findEditableList(store, id) {
    var lists = store.lists.filter(function (list) { return list.id === id; });
    if (lists.length !== 1) throw new Error('无法定位这张本地歌单，请重新打开歌单');
    return lists[0];
  }

  function undoReservation(store) {
    return store.gdrUndo && store.gdrUndo.expires > Date.now() ? store.gdrUndo : null;
  }

  function removeStoredTrack(listId, key) {
    var store = readStore(true);
    var list = findEditableList(store, listId);
    var keys = list.items.map(trackKey);
    var index = keys.indexOf(key);
    if (index < 0) throw new Error('这首歌已不在当前歌单');
    if (keys.lastIndexOf(key) !== index) throw new Error('歌单中有重复的曲目 ID，未移出');
    var hold = { listId: listId, key: key, expires: Date.now() + UNDO_MS, token: Math.random().toString(36) };
    var undo = Object.assign({ item: list.items[index], index: index, before: keys[index - 1], after: keys[index + 1] }, hold);
    // 只为最近一次移出预留一个位置，期限内不要让另一个标签页的追加占满歌单。
    store.gdrUndo = hold;
    list.items.splice(index, 1);
    return { undo: undo, refreshed: commitPlaylistEdit(store, list) };
  }

  function restoreStoredTrack(record) {
    var store = readStore(true);
    var list = findEditableList(store, record.listId);
    var keys = list.items.map(trackKey);
    if (keys.includes(record.key)) return { restored: false, refreshed: commitPlaylistEdit(store, list, false) };
    var hold = undoReservation(store);
    if (!hold || hold.token !== record.token) throw new Error('这次移出已不能撤销');
    if (list.items.length >= MAX_ITEMS) throw new Error('歌单已满，无法撤销');
    var index = keys.indexOf(record.after);
    if (index < 0) {
      var previous = keys.indexOf(record.before);
      index = previous >= 0 ? previous + 1 : Math.min(record.index, keys.length);
    }
    list.items.splice(index, 0, record.item);
    delete store.gdrUndo;
    return { restored: true, refreshed: commitPlaylistEdit(store, list) };
  }

  function commitPlaylistEdit(store, list, save) {
    var lists = window.musicList;
    var rem = window.rem;
    var index = lists.findIndex(function (entry) { return entry && entry._gdrId === list.id; });
    var items = list.items.map(normalizeItem);
    var keepQueue = index >= 0 && rem && rem.playlist === index;
    if (keepQueue && (!lists[1] || !Array.isArray(lists[1].item) || !lists[1].item.length)) {
      throw new Error('播放队列尚未就绪，请稍后再试');
    }
    var refresh = index >= 0 && rem && rem.dislist === index && rem.isMlist !== false
      ? preparePlaylistRows(items) : null;
    if (save !== false) localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
    // GD 每次切歌会从 rem.playlist 重新取队列。保留当前队列和 playid，不动音频。
    if (keepQueue) rem.playlist = 1;
    if (index >= 0) lists[index].item = items;
    try {
      if (refresh) refresh();
      if (keepQueue && typeof window.refreshSheet === 'function') window.refreshSheet();
      if (panel) renderTargets();
      return true;
    } catch (e) {
      return false;
    }
  }

  function preparePlaylistRows(items) {
    var main = $('#main-list');
    var rem = window.rem;
    var container = rem.mainList && rem.mainList[0];
    if (!main || !container || !main.contains(container) || typeof window.jQuery !== 'function' ||
        typeof window.addListhead !== 'function' || typeof window.addListbar !== 'function' ||
        typeof window.addItem !== 'function') throw new Error('当前页面无法更新歌单，请刷新后再试');
    var draft = document.createElement('div');
    var previousList = rem.mainList;
    // 先用站点的行模板生成新列表。保存成功才替换页面，不调用会回顶或自动播放的 loadList。
    rem.mainList = window.jQuery(draft);
    try {
      window.addListhead();
      if (!items.length) window.addListbar('nodata');
      items.forEach(function (item, i) { window.addItem(i + 1, item.name, item.artist, item.album, item.has_hires); });
    } finally {
      rem.mainList = previousList;
    }
    var nativeY = main.scrollTop;
    var customY = -(parseFloat(container.style.top) || 0);
    return function () {
      var queue = window.musicList[1];
      var playing = queue && queue.item && queue.item[rem.playid];
      rem.playingIndex = playing && rem.paused !== true
        ? items.findIndex(function (item) { return trackKey(item) === trackKey(playing); }) : -1;
      var row = rem.playingIndex >= 0 && $('.list-item[data-no="' + rem.playingIndex + '"]', draft);
      if (row) row.classList.add('list-playing');
      container.replaceChildren.apply(container, Array.from(draft.childNodes));
      var scroll = window.jQuery(main);
      if (container.classList.contains('mCSB_container') && typeof scroll.mCustomScrollbar === 'function') {
        scroll.mCustomScrollbar('update');
        if (customY > 0 && customY !== -(parseFloat(container.style.top) || 0)) {
          scroll.mCustomScrollbar('scrollTo', customY, { scrollInertia: 0, timeout: 0, callbacks: false });
        }
      }
      main.scrollTop = nativeY;
    };
  }

  function siteReady() {
    return Array.isArray(window.musicList) && window.rem &&
      typeof window.loadList === 'function' && $('#btn-area') && $('#sheet-bar') && $('#sheet');
  }

  function appendSheetNode(index, id, name) {
    var marker = $('#sheet-bar');
    var node = document.createElement('div');
    node.className = 'sheet-item';
    node.dataset.no = String(index);
    node.dataset.gdrId = id;
    var cover = document.createElement('img');
    cover.className = 'sheet-cover';
    cover.src = 'images/player_cover.png';
    cover.alt = '';
    var label = document.createElement('p');
    label.className = 'sheet-name';
    label.textContent = '本地歌单 ·' + name;
    node.appendChild(cover);
    node.appendChild(label);
    // 站点的滚动条插件会把歌单项和 sheet-bar 一起包进内部容器。
    marker.parentNode.insertBefore(node, marker);
  }

  function syncLists() {
    if (!siteReady()) return;
    var lists;
    try { lists = readStore().lists; }
    catch (e) { error = e.message; return; }
    lists.forEach(function (list) {
      var index = window.musicList.findIndex(function (x) { return x && x._gdrId === list.id; });
      if (index === -1) {
        index = window.musicList.length;
        window.musicList.push({
          _gdrId: list.id,
          name: list.name,
          cover: 'images/player_cover.png',
          creatorName: '本机浏览器',
          creatorAvatar: '',
          item: list.items.map(normalizeItem)
        });
      }
      var node = $('#sheet .sheet-item[data-gdr-id="' + list.id + '"]');
      if (!node) appendSheetNode(index, list.id, list.name);
      else {
        node.dataset.no = String(index);
        var label = $('.sheet-name', node);
        if (label) label.textContent = '本地歌单 ·' + list.name;
      }
    });
  }

  function status(message, kind) {
    var out = $('#gdr-status', panel);
    if (!out) return;
    out.textContent = message;
    out.dataset.kind = kind || '';
  }

  function renderTargets(selectedId) {
    var select = $('#gdr-target', panel);
    var wanted = selectedId === undefined ? select.value : selectedId;
    select.replaceChildren();
    var opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '新建本地歌单';
    select.appendChild(opt);
    try {
      readStore().lists.forEach(function (list) {
        var o = document.createElement('option');
        o.value = list.id;
        o.textContent = '追加到：' + list.name + '（' + list.items.length + ' 首）';
        select.appendChild(o);
      });
    } catch (e) { status(e.message, 'error'); }
    if (wanted && [...select.options].some(function (x) { return x.value === wanted; })) select.value = wanted;
    $('#gdr-name-row', panel).hidden = !!select.value;
  }

  function renderPreview() {
    var box = $('#gdr-preview', panel);
    box.replaceChildren();
    if (!preview) {
      box.textContent = '选择本地推荐 JSON 后，在这里核对曲目。';
      $('#gdr-save', panel).disabled = true;
      return;
    }
    if (!preview.items.length) box.textContent = '这是空歌单备份，可恢复为新的本地歌单。';
    preview.items.forEach(function (it, index) {
      var row = document.createElement('div');
      row.className = 'gdr-track';
      var number = document.createElement('span');
      number.className = 'gdr-index';
      number.textContent = String(index + 1).padStart(2, '0');
      var desc = document.createElement('span');
      desc.textContent = it.name + ' — ' + it.artist + (it.album ? ' / ' + it.album : '');
      row.appendChild(number);
      row.appendChild(desc);
      box.appendChild(row);
    });
    if (preview.rejectedDetails.length) {
      var skipped = document.createElement('div');
      skipped.className = 'gdr-skipped';
      skipped.textContent = '未导入：' + preview.rejectedDetails.slice(0, 5).join('；') +
        (preview.rejectedDetails.length > 5 ? '；另有 ' + (preview.rejectedDetails.length - 5) + ' 条' : '');
      box.appendChild(skipped);
    }
    $('#gdr-save', panel).disabled = false;
  }

  function parseImport(data) {
    var acceptedFormats = [FORMAT, LEGACY_EMBEAT_FORMAT, GD_MATCH_FORMAT];
    if (!data || acceptedFormats.indexOf(data.format) === -1 || !Array.isArray(data.items)) {
      throw new Error('文件不是本工具生成的推荐歌单 JSON');
    }
    if (data.items.length > MAX_ITEMS || (!data.items.length && data.format !== FORMAT)) {
      throw new Error('一份歌单应有 1～' + MAX_ITEMS + ' 首');
    }
    var items = [], seen = new Set(), rejectedDetails = [];
    data.items.forEach(function (row, index) {
      try {
        var item = normalizeItem(row);
        var key = item.source + ':' + item.id;
        if (seen.has(key)) {
          rejectedDetails.push(item.source === 'embeat' ? '第 ' + (index + 1) + ' 首：Spotify ID 重复' : '第 ' + (index + 1) + ' 首：来源 ID 重复');
          return;
        }
        seen.add(key);
        items.push(item);
      } catch (e) {
        rejectedDetails.push('第 ' + (index + 1) + ' 首：' + e.message);
      }
    });
    if (!items.length && data.items.length) throw new Error('没有符合要求的歌曲');
    return { name: validName(data.name || '本地音乐推荐'), items: items,
      rejected: rejectedDetails.length, rejectedDetails: rejectedDetails };
  }

  async function loadFile() {
    var input = $('#gdr-file', panel);
    var file = input.files && input.files[0];
    preview = null;
    renderPreview();
    if (!file) { status('尚未选择文件'); return; }
    if (file.size > MAX_FILE_BYTES) { status('JSON 超过 2 MB，未读取', 'error'); return; }
    try {
      preview = parseImport(JSON.parse(await file.text()));
      $('#gdr-name', panel).value = preview.name;
      renderPreview();
      status(preview.items.length ? '待确认：' + preview.items.length + ' 首可导入' +
        (preview.rejected ? '，' + preview.rejected + ' 条重复或无效已跳过' : '') + '。' : '');
    } catch (e) {
      status('读取失败：' + e.message, 'error');
    }
  }

  async function saveImport() {
    if (!preview) return;
    var targetId = $('#gdr-target', panel).value, committed = false;
    var empty = !preview.items.length;
    if (empty && targetId) { status('请选择「新建本地歌单」恢复空歌单'); return; }
    try {
      var snapshot = localStorage.getItem(STORAGE_KEY);
      var next = readStore(true, snapshot);
      var list = targetId ? findEditableList(next, targetId) : null;
      if (!list) {
        if (next.lists.length >= MAX_LISTS) throw new Error('本地歌单最多 ' + MAX_LISTS + ' 个');
        var name = validName($('#gdr-name', panel).value);
        if (next.lists.some(function (x) { return x.name === name; })) {
          throw new Error('已有同名本地歌单；请选择追加，或改个名字');
        }
        list = { id: 'gdr-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10), name: name, items: [] };
        next.lists.push(list);
      }
      var existing = new Set(list.items.map(trackKey));
      var added = preview.items.filter(function (x) { return !existing.has(trackKey(x)); });
      if (!empty && !added.length) { status('这些歌已在目标歌单中，没有重复添加'); return; }
      var total = list.items.length + added.length;
      if (total > MAX_ITEMS) throw new Error('加入后超过 ' + MAX_ITEMS + ' 首上限');
      var hold = undoReservation(next);
      if (total === MAX_ITEMS && hold && hold.listId === list.id && !existing.has(hold.key) &&
          !added.some(function (item) { return trackKey(item) === hold.key; })) {
        throw new Error('有一首歌还可撤销移出，请等撤销提示结束后再追加');
      }
      var confirmText = empty ? '保存空歌单“' + list.name + '”吗？' : '将 ' + added.length + ' 首曲目保存到“' + list.name + '”吗？';
      if (!window.confirm(confirmText +
        (preview.rejected ? '\n文件中另有 ' + preview.rejected + ' 条重复或无效，未加入。' : '') +
        '\n此歌单仅保存在当前浏览器，不会同步到云端服务。')) return;
      await withStoreWrite(function () {
        if (localStorage.getItem(STORAGE_KEY) !== snapshot) throw new Error('本地歌单已更新，请核对后重新保存');
        list.items = list.items.concat(added);
        next.format = FORMAT;
        // 先保存，再更新页面，避免显示没有持久化的内容。
        localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      });
      committed = true;
      var index = window.musicList.findIndex(function (x) { return x && x._gdrId === list.id; });
      if (index >= 0) {
        window.musicList[index].item = list.items.map(normalizeItem);
      }
      syncLists();
      renderTargets(list.id);
      index = window.musicList.findIndex(function (x) { return x && x._gdrId === list.id; });
      if (index >= 0) window.loadList(index);
      status(empty ? '已恢复空歌单“' + list.name + '”' :
        '已保存 ' + added.length + ' 首到“' + list.name + '”。点击歌曲行即可播放。', 'success');
    } catch (e) {
      status((committed ? '已保存，但页面显示失败；请刷新后查看：' : '未保存：') + e.message, 'error');
    }
  }

  function exportSelected() {
    var id = $('#gdr-target', panel).value;
    if (!id) { status('先选择一个已有的本地歌单', 'error'); return; }
    try {
      var list = readStore().lists.find(function (x) { return x.id === id; });
      if (!list) throw new Error('歌单不存在');
      var content = JSON.stringify({ format: FORMAT, name: list.name, items: list.items }, null, 2);
      var blob = new Blob([content], { type: 'application/json;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = list.name.replace(/[\\/:*?"<>|]/g, '_') + '.json';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
      status('已导出歌单备份');
    } catch (e) { status('导出失败：' + e.message, 'error'); }
  }

  function buildPanel() {
    if (panel) return panel;
    var style = document.createElement('style');
    style.id = 'gdr-style';
    style.textContent = [
      '#gdr-panel{--gdr-ink:#e9eee9;--gdr-muted:#9ba9a1;--gdr-accent:#31c27c;position:fixed;left:16px;top:64px;z-index:100002;width:min(432px,calc(100vw - 32px));max-height:calc(100vh - 82px);display:none;flex-direction:column;background:#151c19;border:1px solid #355043;border-radius:10px;box-shadow:0 20px 54px #0009;color:var(--gdr-ink);font:13px/1.6 "Microsoft YaHei",sans-serif}',
      '#gdr-panel.gdr-open{display:flex}',
      '#gdr-panel *{box-sizing:border-box}',
      '#gdr-panel .gdr-head{padding:13px 16px 10px;border-bottom:1px solid #2b3c32;display:flex;align-items:center;justify-content:space-between}',
      '#gdr-panel h2{font:normal 20px/1.2 Georgia,"Noto Serif CJK SC",serif;margin:0;letter-spacing:.02em;color:#f0fff5}',
      '#gdr-panel .gdr-kicker{display:block;color:var(--gdr-accent);font:10px/1.2 Arial,sans-serif;letter-spacing:.16em;margin-bottom:4px}',
      '#gdr-panel .gdr-close{border:0;background:none;color:#a9b9ae;font-size:24px;cursor:pointer;line-height:1;padding:0 4px}',
      '#gdr-panel .gdr-close:hover{color:#fff}',
      '#gdr-panel .gdr-body{overflow:auto;padding:12px 16px 16px}',
      '#gdr-panel .gdr-note{color:var(--gdr-muted);font-size:12px;margin:0 0 12px}',
      '#gdr-panel .gdr-label{display:block;font-size:12px;color:#c7d5cc;margin:10px 0 5px}',
      '#gdr-panel input[type=file],#gdr-panel input[type=text],#gdr-panel select{width:100%;padding:7px 9px;background:#0e1511;color:#e9eee9;border:1px solid #476052;border-radius:5px;outline:none;font:13px "Microsoft YaHei",sans-serif}',
      '#gdr-panel input:focus,#gdr-panel select:focus,#gdr-panel button:focus-visible{outline:2px solid #6ff5a5;outline-offset:2px}',
      '#gdr-panel input[type=file]{font-size:12px}',
      '#gdr-panel #gdr-preview{max-height:205px;overflow:auto;margin-top:11px;padding:6px 8px;background:#101813;border:1px solid #283b30;border-radius:6px;color:var(--gdr-muted)}',
      '#gdr-panel .gdr-track{display:flex;gap:10px;padding:5px 0;border-bottom:1px solid #24342a;color:#dce9df;word-break:break-word}',
      '#gdr-panel .gdr-track:last-child{border:0}',
      '#gdr-panel .gdr-index{flex:0 0 24px;font:12px/1.8 Georgia,serif;color:var(--gdr-accent)}',
      '#gdr-panel .gdr-skipped{padding:7px 4px;color:#ffc494;font-size:12px;word-break:break-word}',
      '#gdr-panel .gdr-actions{display:flex;gap:8px;margin-top:14px}',
      '#gdr-panel button.gdr-btn{border:1px solid #577460;background:none;color:#dce9df;border-radius:5px;padding:7px 10px;cursor:pointer;white-space:nowrap}',
      '#gdr-panel button.gdr-btn:hover:not(:disabled){border-color:#9eecb8;color:#fff}',
      '#gdr-panel button.gdr-btn:disabled{opacity:.4;cursor:not-allowed}',
      '#gdr-panel button.gdr-primary{background:var(--gdr-accent);border-color:var(--gdr-accent);color:#07120b;font-weight:600;flex:1}',
      '#gdr-panel button.gdr-primary:hover:not(:disabled){background:#58df95;color:#07120b}',
      '#gdr-panel #gdr-status{min-height:20px;margin-top:10px;font-size:12px;color:#aebeb2;word-break:break-word}',
      '#gdr-panel #gdr-status[data-kind=error]{color:#ffac9c}',
      '#gdr-panel #gdr-status[data-kind=success]{color:#75e4a2}',
      '#gdr-panel [hidden]{display:none!important}',
      '@media(max-width:640px){#gdr-panel{left:8px;top:54px;width:calc(100vw - 16px);max-height:calc(100vh - 64px)}}'
    ].join('');
    document.head.appendChild(style);
    panel = document.createElement('section');
    panel.id = 'gdr-panel';
    panel.setAttribute('aria-label', 'GD Studio 本地歌单导入');
    panel.innerHTML = [
      '<div class="gdr-head"><div><span class="gdr-kicker">GD STUDIO / LOCAL PLAYLISTS</span><h2>本地歌单导入</h2></div><button type="button" class="gdr-close" id="gdr-close" aria-label="关闭">×</button></div>',
      '<div class="gdr-body">',
      '<p class="gdr-note">选择 GD Studio 匹配结果或 Embeat 推荐 JSON，先核对曲目，再保存到当前浏览器。本工具不会修改电脑上的音频文件。</p>',
      '<label class="gdr-label" for="gdr-file">歌单 JSON</label><input id="gdr-file" type="file" accept=".json,application/json">',
      '<div id="gdr-preview" aria-live="polite"></div>',
      '<label class="gdr-label" for="gdr-target">保存位置</label><select id="gdr-target"></select>',
      '<div id="gdr-name-row"><label class="gdr-label" for="gdr-name">新歌单名称</label><input id="gdr-name" type="text" maxlength="60" value="本地音乐歌单"></div>',
      '<div class="gdr-actions"><button type="button" class="gdr-btn gdr-primary" id="gdr-save" disabled>保存到本地歌单</button><button type="button" class="gdr-btn" id="gdr-export" title="备份所选已有歌单">备份</button></div>',
      '<div id="gdr-status" role="status" aria-live="polite"></div>',
      '</div>'
    ].join('');
    document.body.appendChild(panel);
    $('#gdr-file', panel).addEventListener('change', loadFile);
    $('#gdr-target', panel).addEventListener('change', function () {
      $('#gdr-name-row', panel).hidden = !!this.value;
    });
    $('#gdr-save', panel).addEventListener('click', saveImport);
    $('#gdr-export', panel).addEventListener('click', exportSelected);
    $('#gdr-close', panel).addEventListener('click', function () { panel.classList.remove('gdr-open'); });
    renderTargets();
    renderPreview();
    return panel;
  }

  function openPanel() {
    buildPanel().classList.add('gdr-open');
    renderTargets();
    if (error) status(error, 'error');
  }

  function editError(error) {
    if (error instanceof SyntaxError) return '本地歌单数据格式异常';
    if (error && /^(QuotaExceededError|SecurityError)$/.test(error.name)) return '浏览器无法保存歌单';
    return error && error.message || '请稍后再试';
  }

  function showPlaylistNotice(message, record) {
    clearTimeout(noticeTimer);
    var old = $('#gdr-playlist-notice');
    if (old) old.remove();
    var notice = document.createElement('div');
    notice.id = 'gdr-playlist-notice';
    var text = document.createElement('span');
    text.setAttribute('role', 'status');
    text.textContent = message;
    notice.appendChild(text);
    if (record) {
      var expires = record.expires;
      var undo = document.createElement('button');
      undo.type = 'button';
      undo.textContent = '撤销';
      undo.addEventListener('keydown', function (event) { event.stopPropagation(); });
      undo.addEventListener('click', async function () {
        if (!notice.isConnected || Date.now() >= expires) { notice.remove(); return; }
        undo.disabled = true;
        try {
          var result = await withStoreWrite(function () { return restoreStoredTrack(record); });
          // 另一条操作若已显示提示，不用旧的异步结果覆盖它。
          if (!notice.isConnected) return;
          var message = result.restored ? '已恢复《' + record.item.name + '》' : '这首歌已在歌单中';
          showPlaylistNotice(message + (result.refreshed ? '' : '，请重新打开歌单查看'));
        } catch (e) {
          text.textContent = '未能撤销：' + editError(e);
          undo.disabled = false;
        }
      });
      notice.appendChild(undo);
    }
    document.body.appendChild(notice);
    var duration = record ? Math.max(0, record.expires - Date.now()) : 3500;
    noticeTimer = setTimeout(function () { notice.remove(); }, duration);
  }

  function bindRemoveAction(layer, dialog, layerIndex, listId, key) {
    var button = $('.gdr-remove-track', dialog);
    if (!button) return;
    var feedback = $('.gdr-track-edit-error', dialog);
    button.addEventListener('click', async function () {
      button.disabled = true;
      try {
        var result = await withStoreWrite(function () {
          var rem = window.rem;
          var current = rem && window.musicList[rem.dislist];
          if (!current || current._gdrId !== listId || rem.isMlist === false) {
            throw new Error('歌单已切换，请重新打开歌曲菜单');
          }
          return removeStoredTrack(listId, key);
        });
        layer.close(layerIndex);
        showPlaylistNotice('已移出《' + result.undo.item.name + '》' +
          (result.refreshed ? '' : '，请重新打开歌单查看'), result.undo);
      } catch (e) {
        feedback.textContent = '未移出：' + editError(e);
        feedback.hidden = false;
        button.disabled = false;
      }
    });
  }

  function installSongMenu() {
    var showInfo = window.musicInfo;
    var layer = window.layer;
    if (typeof showInfo !== 'function' || showInfo.gdrPlaylistEdit || !layer ||
        typeof layer.open !== 'function' || typeof layer.close !== 'function') return;
    if (!$('#gdr-song-edit-style')) {
      var style = document.createElement('style');
      style.id = 'gdr-song-edit-style';
      style.textContent = [
        '.gdr-song-dialog .layui-layer-content{overflow-wrap:anywhere}',
        '.gdr-song-dialog .info-btn,.gdr-song-dialog .info-btn-ai{white-space:nowrap}',
        '.gdr-song-edit{margin-top:12px;padding-top:10px;border-top:1px solid #ddd}',
        '.gdr-song-edit .gdr-remove-track{box-sizing:border-box;width:100%;min-height:44px;padding:8px 12px;border:1px solid #dfb7b2;border-radius:6px;background:#fff4f1;color:#902c22;font:inherit;font-weight:600;cursor:pointer}',
        '.gdr-song-edit .gdr-remove-track:active{background:#ffe4dd}',
        '.gdr-song-edit .gdr-track-edit-error{margin-top:6px;color:#902c22;overflow-wrap:anywhere}',
        '#gdr-playlist-notice{position:fixed;z-index:19891050;left:50%;bottom:calc(72px + env(safe-area-inset-bottom, 0px));transform:translateX(-50%);display:flex;align-items:center;gap:8px;box-sizing:border-box;width:max-content;max-width:calc(100vw - 24px);min-height:44px;padding:4px 10px 4px 12px;border:1px solid #5d7065;border-radius:8px;background:#202923;color:#f3f7f3;box-shadow:0 3px 14px #0005;font-size:14px}',
        '#gdr-playlist-notice span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere}',
        '#gdr-playlist-notice button{flex:none;min-height:44px;min-width:56px;padding:0 8px;border:0;border-radius:4px;background:transparent;color:#9bf1b8;font:inherit;font-weight:600;cursor:pointer}',
        '#gdr-playlist-notice button:focus-visible,.gdr-remove-track:focus-visible{outline:2px solid #388658;outline-offset:2px}'
      ].join('');
      document.head.appendChild(style);
    }
    function songInfoWithEdit(listIndex, itemIndex) {
      var rem = window.rem;
      var list = window.musicList[listIndex];
      var track = list && list.item && list.item[itemIndex];
      if (!track || !list._gdrId || !rem || rem.dislist !== listIndex || rem.isMlist === false) {
        return showInfo.apply(this, arguments);
      }
      var listId = list._gdrId, key = trackKey(track);
      var open = layer.open;
      // 只扩展这次歌曲详情窗口；不接管原站菜单或其他弹层。
      function openSongDialog(options) {
        if (!options || options.type !== 0 || typeof options.content !== 'string' ||
            !options.content.includes('class="info-btn"')) return open.apply(this, arguments);
        var success = options.success;
        var edited = Object.assign({}, options, {
          skin: (options.skin ? options.skin + ' ' : '') + 'gdr-song-dialog',
          content: options.content + '<div class="gdr-song-edit"><button type="button" class="gdr-remove-track">移出歌单</button>' +
            '<div class="gdr-track-edit-error" role="status" hidden></div></div>',
          success: function (dialog, layerIndex) {
            if (typeof success === 'function') success.apply(this, arguments);
            if (dialog && dialog[0]) {
              var close = $('.layui-layer-close', dialog[0]);
              if (close && !close.getAttribute('aria-label')) close.setAttribute('aria-label', '关闭歌曲详情');
              bindRemoveAction(layer, dialog[0], layerIndex, listId, key);
            }
          }
        });
        if (rem.isMobile) {
          // 无标题的原站关闭键凸出窗口，窄屏两侧要留出触控空间。
          edited.maxWidth = Math.min(options.maxWidth || 360, document.documentElement.clientWidth - 40);
        }
        return open.call(this, edited);
      }
      layer.open = openSongDialog;
      try { return showInfo.apply(this, arguments); }
      finally { if (layer.open === openSongDialog) layer.open = open; }
    }
    songInfoWithEdit.gdrPlaylistEdit = true;
    window.musicInfo = songInfoWithEdit;
  }

  function installButton() {
    if (!siteReady()) return;
    syncLists();
    installSongMenu();
    if ($('#gdr-open-btn')) return;
    var button = document.createElement('span');
    button.id = 'gdr-open-btn';
    button.className = 'btn';
    button.textContent = '导入歌单';
    button.title = '导入 GD Studio 匹配结果或 Embeat 推荐歌单';
    button.addEventListener('click', openPanel);
    $('#btn-area').appendChild(button);
  }

  var started = Date.now();
  (function waitForSite() {
    if (siteReady()) {
      installButton();
      setInterval(installButton, 3000);
    } else if (Date.now() - started < 20000) {
      setTimeout(waitForSite, 250);
    } else {
      console.warn('[GD推荐导入] 站点初始化超时，未启用');
    }
  })();
})();
