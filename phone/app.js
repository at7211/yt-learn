// yt-learn on an iPhone or iPad: pick a lesson, watch it with the two-line subtitle. Read-only (phone/server.py).
import { cueIndexAt, flattenHits, activeHitAt } from './timing.js';
import { clickWord, dictWord, dictUrl } from './dict.js';

const $ = (id) => document.getElementById(id);
function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
const clock = (s) => Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0');

async function getJson(url) {
  const res = await fetch(url, { signal: AbortSignal.timeout(20000) });
  if (!res.ok) throw new Error(res.status === 404 ? '找不到這堂課' : 'server 回應 ' + res.status);
  return res.json();
}

// ---------------------------------------------------------------- list
function lessonRow(l) {
  const a = el('a');
  a.href = '/?v=' + encodeURIComponent(l.videoId);
  const img = el('img');
  img.src = 'https://i.ytimg.com/vi/' + l.videoId + '/mqdefault.jpg';
  img.alt = '';
  img.loading = 'lazy';
  const text = el('div');
  text.append(el('b', l.title || l.videoId),
    el('span', [l.channel, l.duration && clock(l.duration), l.vocabCount + ' 個單字'].filter(Boolean).join('・')));
  a.append(img, text);
  const li = el('li');
  li.append(a);
  return li;
}

// The home-screen app has no reload button of its own: the list reloads from #refresh and whenever the
// app comes back to the front. A failed reload keeps the list that is already there.
let shown = null;
async function loadList() {
  if ($('refresh').disabled) return;
  $('refresh').disabled = true;
  try {
    const list = await getJson('/lessons');
    const now = new Date().toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit', hour12: false });
    $('home-note').textContent = (list.length ? list.length + ' 堂 YouTube 課程' : '還沒有 YouTube 課程') + '・' + now + ' 更新';
    if (JSON.stringify(list) !== shown) { // unchanged: keep the rows, so nothing flickers or scrolls
      shown = JSON.stringify(list);
      $('lessons').replaceChildren(...list.map(lessonRow));
    }
  } catch (e) {
    $('home-note').textContent = '連不到 Mac：請確認 Mac 開著、兩邊的 Tailscale 都已連線，再按重新整理。';
  } finally {
    $('refresh').disabled = false;
  }
}

function showHome() {
  $('home').hidden = false;
  $('refresh').onclick = loadList;
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') loadList(); });
  window.addEventListener('pageshow', (e) => { if (e.persisted) loadList(); }); // swiped back from a lesson
  loadList();
}

// ---------------------------------------------------------------- player
const S = { lesson: null, flat: [], vocab: new Map(), player: null, ready: false, t: 0, key: null, cue: -1, hit: -1,
            pending: null, touched: 0 };

function problem(text, id) {
  const a = el('a', '在 YouTube 開啟');
  a.href = 'https://www.youtube.com/watch?v=' + id;
  a.target = '_blank';
  a.rel = 'noopener';
  $('problem').replaceChildren(text + ' ', a);
  $('problem').hidden = false;
}

async function showLesson(id) {
  $('player').hidden = false;
  try {
    S.lesson = await getJson('/lessons/' + encodeURIComponent(id) + '.json');
  } catch (e) {
    $('problem').textContent = '無法載入課程：' + e.message;
    $('problem').hidden = false;
    return;
  }
  const { cues, words, vocab } = S.lesson;
  document.title = S.lesson.title || id;
  S.vocab = new Map(vocab.map((v) => [v.id, v]));
  S.flat = flattenHits(vocab, words);
  $('vocab').replaceChildren(...S.flat.map((h) => {
    const li = el('li');
    li.append(el('b', S.vocab.get(h.vocabId).term), el('span', S.vocab.get(h.vocabId).zh));
    li.onclick = () => seek(h.start - 0.3);
    return li;
  }));
  $('lines').replaceChildren(...cues.map((c, i) => {
    const li = el('li');
    li.append(el('p', c.en), el('p', c.zh));
    li.onclick = () => seek(cueStart(i));
    return li;
  }));
  for (const n of ['vocab', 'lines']) $(n).addEventListener('touchmove', () => { S.touched = Date.now(); }, { passive: true });
  wire();
  loadPlayer(id);
}

function loadPlayer(id) {
  window.onYouTubeIframeAPIReady = () => {
    S.player = new window.YT.Player('yt', {
      videoId: id,
      // controls stay on: iOS only starts an embed from a tap inside it
      playerVars: { playsinline: 1, fs: 0, rel: 0, cc_load_policy: 0, controls: 1 },
      events: {
        onReady: () => { S.ready = true; setInterval(tick, 100); },
        onStateChange: (e) => {
          const on = e.data === window.YT.PlayerState.PLAYING;
          if (on) {
            $('sheet').hidden = true;
            try { S.player.unloadModule('captions'); } catch (err) { /* YouTube's own captions: not fatal */ }
          }
          document.body.classList.toggle('playing', on);
          $('play').textContent = on ? '⏸︎' : '▶︎';
          $('play').setAttribute('aria-label', on ? '暫停' : '播放');
        },
        onError: (e) => problem([101, 150].includes(e.data) ? '影片作者不允許在其他網頁播放。' : '影片無法播放（錯誤 ' + e.data + '）。', id),
      },
    });
  };
  const s = el('script');
  s.src = 'https://www.youtube.com/iframe_api';
  s.onerror = () => problem('連不到 YouTube。', id);
  document.head.append(s);
}

const playing = () => S.ready && S.player.getPlayerState() === window.YT.PlayerState.PLAYING;
const cueStart = (i) => S.lesson.words[S.lesson.cues[i].a].t;

function tick() {
  let t = S.player.getCurrentTime() || 0;
  // the embed reports the old time for a moment after a seek
  if (S.pending && Math.abs(t - S.pending.t) > 0.75 && Date.now() < S.pending.until) t = S.pending.t;
  else S.pending = null;
  render(t);
}

function seek(t) {
  if (!S.ready) return;
  t = Math.max(0, t);
  S.touched = 0;
  S.player.seekTo(t, true);
  S.player.playVideo();
  S.pending = { t, until: Date.now() + 2500 };
  render(t);
}

function step(d) {
  const { cues } = S.lesson;
  let i = -1; // the last line that has started: a pause between lines counts as the line before it
  while (i + 1 < cues.length && cueStart(i + 1) <= S.t + 0.01) i++;
  seek(cueStart(Math.min(cues.length - 1, Math.max(0, i + d))));
}

function render(t) {
  S.t = t;
  const { cues, words } = S.lesson;
  const ci = cueIndexAt(cues, words, t);
  const active = activeHitAt(S.flat, cues, words, t);
  const hi = active ? S.flat.findIndex((h) => h.vocabId === active.vocabId && h.hitIdx === active.hitIdx) : -1;
  const key = ci + '|' + hi;
  if (key === S.key) return;
  S.key = key;
  const hit = hi >= 0 && S.flat[hi].cue === ci ? S.flat[hi] : null;
  const cue = cues[ci];
  const parts = [];
  let kw = null;
  (cue ? cue.tokens : []).forEach((tok, k) => {
    const w = el('span', tok, 'w');
    const inHit = hit && cue.a + k >= hit.a && cue.a + k <= hit.b;
    if (inHit && kw) { kw.append(' ', w); return; }
    if (k) parts.push(' ');
    if (!inHit) { parts.push(w); return; }
    kw = el('span', null, 'kw');
    kw.dataset.term = S.vocab.get(hit.vocabId).term;
    kw.append(w);
    parts.push(kw);
  });
  $('en').replaceChildren(...parts);
  $('zh').textContent = cue ? cue.zh : '';
  if (ci >= 0) mark('lines', 'cue', ci);
  if (hi >= 0) mark('vocab', 'hit', hi);
}

// Highlight row i of a list and keep it in view, unless a finger scrolled the list in the last 5 s.
function mark(list, field, i) {
  const box = $(list);
  box.children[S[field]]?.classList.remove('on');
  S[field] = i;
  box.children[i].classList.add('on');
  follow(list, field);
}
function follow(list, field) {
  const box = $(list), row = box.children[S[field]];
  if (!row || !box.clientHeight || Date.now() - S.touched < 5000) return;
  box.scrollTo({ top: row.offsetTop - (box.clientHeight - row.offsetHeight) / 2, behavior: 'smooth' });
}

function lookUp(target) {
  const word = dictWord(clickWord(target));
  if (!word) return;
  if (playing()) S.player.pauseVideo();
  const term = target.closest('.kw')?.dataset.term;
  const v = term && S.lesson.vocab.find((x) => x.term === term);
  $('sheet-word').textContent = word;
  $('sheet-zh').textContent = v ? v.zh : '';
  $('sheet-dict').href = dictUrl(word);
  $('sheet').hidden = false;
}

function wire() {
  $('prev').onclick = () => step(-1);
  $('next').onclick = () => step(1);
  $('replay').onclick = () => step(0);
  $('play').onclick = () => { if (S.ready) playing() ? S.player.pauseVideo() : S.player.playVideo(); };
  $('toggle-zh').onclick = () => {
    const off = document.body.classList.toggle('no-zh');
    $('toggle-zh').setAttribute('aria-pressed', String(!off));
  };
  $('en').onclick = (e) => lookUp(e.target);
  $('sheet-go').onclick = () => { $('sheet').hidden = true; S.player.playVideo(); };
  const tab = (name) => {
    for (const n of ['vocab', 'lines']) {
      $(n).hidden = n !== name;
      $('tab-' + n).setAttribute('aria-selected', String(n === name));
    }
    S.touched = 0;
    follow(name, name === 'vocab' ? 'hit' : 'cue');
  };
  // iPadOS can put an element in full screen (an iPhone only a bare video): the whole player goes, so the
  // line, the buttons and the word sheet stay on top of the picture.
  const onSide = matchMedia('(orientation: landscape) and (max-height: 520px)');
  const fullEl = () => document.fullscreenElement || document.webkitFullscreenElement || null;
  const enter = $('player').requestFullscreen || $('player').webkitRequestFullscreen;
  const layout = () => {
    const full = Boolean(fullEl());
    document.body.classList.toggle('full', full);
    document.body.classList.toggle('overlay', full || onSide.matches);
    $('full').setAttribute('aria-label', full ? '離開全螢幕' : '全螢幕');
    for (const [list, field] of [['vocab', 'hit'], ['lines', 'cue']]) follow(list, field);
  };
  $('full').hidden = !(enter && (document.fullscreenEnabled || document.webkitFullscreenEnabled));
  $('full').onclick = () => {
    if (fullEl()) (document.exitFullscreen || document.webkitExitFullscreen).call(document);
    else Promise.resolve(enter.call($('player'))).catch(() => {});
  };
  for (const ev of ['fullscreenchange', 'webkitfullscreenchange']) document.addEventListener(ev, layout);
  onSide.addEventListener('change', layout);
  layout();
  $('tab-vocab').onclick = () => tab('vocab');
  $('tab-lines').onclick = () => tab('lines');
}

const id = new URLSearchParams(location.search).get('v');
if (id) showLesson(id);
else showHome();
window.__yt = S; // for checks from the console
