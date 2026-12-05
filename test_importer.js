const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, 'gd-embeat-import.user.js'), 'utf8');
const marker = '  var started = Date.now();';
assert(source.includes(marker));
assert(!/\b[A-Z]:[\\/](?!\/)/i.test(source), 'published importer must not include an absolute Windows path');
const instrumented = source.replace(marker,
  `  window.__gdrTest = { normalizeItem, parseImport, readStore, validName,
    removeStoredTrack: typeof removeStoredTrack === 'function' ? removeStoredTrack : undefined,
    restoreStoredTrack: typeof restoreStoredTrack === 'function' ? restoreStoredTrack : undefined };\n` + marker);
const storage = new Map();
let blockWrites = false;
const localStorage = {
  getItem(k) { return storage.get(k) || null; },
  setItem(k, v) {
    if (blockWrites) throw new Error('storage unavailable');
    storage.set(k, v);
  },
};
const window = { musicList: [], rem: null, localStorage, location: { href: 'https://music.gdstudio.xyz/' } };
const document = { querySelector() { return null; } };
const fakeTimeout = () => 0;
new Function('window','document','localStorage','setTimeout','setInterval','console',instrumented)(window,document,localStorage,fakeTimeout,fakeTimeout,console);
const test = window.__gdrTest;
const A = {id:'A'.repeat(22),name:'Test Song',artist:['Test Artist'],album:'Album',source:'embeat'};
const B = {id:'B'.repeat(22),name:'Second Song',artist:'Other Artist',album:'',source:'embeat'};
let parsed = test.parseImport({format:'gd-embeat-playlist-v1',name:'Test Playlist',items:[A,A,B]});
assert.equal(parsed.items.length,2);
assert.equal(parsed.rejected,1);
assert.match(parsed.rejectedDetails[0],/第 2 首：Spotify ID 重复/);
assert.equal(parsed.items[0].artist,'Test Artist');
assert.equal(parsed.items[0].url_id,'A'.repeat(22));
assert.equal(parsed.items[0].url,null);
assert.throws(()=>test.parseImport({format:'bad',items:[A]}),/不是本工具/);
const C = {id:'1234567890',name:'GD Studio Track',artist:['Artist One','Artist Two'],album:'Album',source:'netease',url_id:'1234567890',pic_id:'cover-1',lyric_id:'1234567890'};
assert.equal(test.normalizeItem({...C,source:'netease'}).source,'netease');
assert.throws(()=>test.normalizeItem({...C,source:'unknown'}),/音乐源/);
assert.throws(()=>test.normalizeItem({...A,id:'<script>'}),/ID 格式/);
assert.throws(()=>test.normalizeItem({...A,name:'<img src=x>'}),/不支持/);
assert.throws(()=>test.validName('<unsafe>'),/不能包含/);
storage.set('gdr_local_playlists_v1',JSON.stringify({format:'gd-embeat-playlist-v1',lists:[{id:'gdr-1',name:'Old',items:[A]}]}));
assert.equal(test.readStore().lists.length,1);
assert.equal(test.readStore().format,'gd-local-playlists-v1');
storage.set('gdr_local_playlists_v1','{broken-json');
assert.throws(()=>test.readStore(),/JSON/);
parsed = test.parseImport({format:'gd-studio-match-v1',name:'GD Studio Matches',items:[C]});
assert.equal(parsed.items.length,1);
assert.equal(parsed.items[0].source,'netease');
assert.equal(parsed.items[0].id,'1234567890');
assert.equal(parsed.items[0].artist,'Artist One, Artist Two');
assert.equal(parsed.items[0].url_id,'1234567890');
assert.equal(parsed.items[0].pic_id,'cover-1');
parsed = test.parseImport({format:'gd-studio-match-v1',name:'GD Studio Matches with invalid row',items:[C,{...C,source:'https://evil.invalid'}]});
assert.equal(parsed.items.length,1);
assert.match(parsed.rejectedDetails[0],/不支持的音乐源/);

const key = 'gdr_local_playlists_v1';
const D = { ...C, source: 'tencent', customMetadata: { keep: true } };
const E = { ...C, id: '2' };
const setStore = data => storage.set(key, JSON.stringify(data));
const saved = () => JSON.parse(storage.get(key));
const initial = {
  format: 'gd-local-playlists-v1', meta: { keep: 'raw' },
  lists: [
    { id: 'gdr-1', name: 'Editable', items: [D, C, E] },
    { id: 'gdr-2', name: 'Other', items: [C], meta: { keep: true } },
  ],
};
setStore(initial);
assert.equal(typeof test.removeStoredTrack, 'function', 'the importer offers persisted track removal');
assert.equal(typeof test.restoreStoredTrack, 'function', 'the importer offers track-level undo');
const out = test.removeStoredTrack('gdr-1', 'netease:1234567890');
assert.equal(out.refreshed, true);
assert.deepEqual(saved(), { ...initial, lists: [{ ...initial.lists[0], items: [D, E] }, initial.lists[1]] });
assert.throws(() => test.removeStoredTrack('gdr-1', 'netease:1234567890'), /歌单/);
const appended = { ...C, id: '3' };
const latest = saved();
latest.lists[0].items.push(appended);
setStore(latest);
assert.equal(test.restoreStoredTrack(out.undo).restored, true);
assert.deepEqual(saved().lists[0].items, [D, C, E, appended]);
assert.equal(test.restoreStoredTrack(out.undo).restored, false);
assert.deepEqual(saved().lists[0].items, [D, C, E, appended]);

const last = test.removeStoredTrack('gdr-2', 'netease:1234567890');
assert.deepEqual(saved().lists[1], { ...initial.lists[1], items: [] });
assert.equal(test.restoreStoredTrack(last.undo).restored, true);
assert.deepEqual(saved().lists[1], initial.lists[1]);

const playingQueue = [D, C, E, appended];
const history = [0, 1];
window.musicList = [null, { item: playingQueue }, null, { item: [C] }, { _gdrId: 'gdr-1', item: playingQueue }];
window.rem = { playlist: 4, dislist: 3, playid: 1, prevPlayIds: history };
const snapshot = storage.get(key);
blockWrites = true;
assert.throws(() => test.removeStoredTrack('gdr-1', 'netease:1234567890'), /storage unavailable/);
assert.equal(storage.get(key), snapshot);
assert.equal(window.musicList[4].item, playingQueue);
assert.equal(window.rem.playlist, 4);
blockWrites = false;
assert.equal(test.removeStoredTrack('gdr-1', 'netease:1234567890').refreshed, true);
assert.deepEqual(window.musicList[4].item.map(x => x.id), [D.id, E.id, appended.id]);
assert.equal(window.rem.playlist, 1);
assert.equal(window.rem.playid, 1);
assert.equal(window.rem.prevPlayIds, history);
assert.equal(window.musicList[1].item, playingQueue);
assert.equal(window.musicList[1].item[1], C);

setStore({ ...initial, lists: [{ ...initial.lists[0], items: [C, C] }] });
const duplicateSnapshot = storage.get(key);
assert.throws(() => test.removeStoredTrack('gdr-1', 'netease:1234567890'), /曲目/);
assert.equal(storage.get(key), duplicateSnapshot);
storage.set(key, '{broken-json');
assert.throws(() => test.removeStoredTrack('gdr-1', 'netease:1234567890'), /JSON/);
assert.equal(storage.get(key), '{broken-json');
console.log('Importer and playlist editing checks passed');
