/* 本機首頁的 content script：頁面 ⇄ worker 的橋。只轉送 ytlearn:ping / ytlearn:capture，回覆與 status 原樣丟回頁面。
   另外在頁面看得見時定期送 ytlearn:wake：server 閒置會自己關掉，看著頁面時要讓它開著。 */
(() => {
  const ORIGIN = 'http://127.0.0.1:8765';
  const UNREACHABLE = '擴充功能未回應，請重新載入擴充功能與本頁';
  const WAKE_EVERY_MS = 5 * 60 * 1000; // well under the server's 30-minute idle exit (native/host.py)
  let version = '';
  try { version = chrome.runtime.getManifest().version; } catch (e) { console.log('[yt-learn]', 'ignored', e); }

  const mark = () => {
    if (!document.documentElement) return false;
    document.documentElement.dataset.ytlearnExt = version;
    return true;
  };
  if (!mark()) document.addEventListener('readystatechange', mark, { once: true });

  const post = (msg) => window.postMessage(msg, ORIGIN);
  const unreachable = (videoId) => post({
    type: 'ytlearn:status',
    videoId: typeof videoId === 'string' ? videoId : undefined,
    state: 'error',
    message: UNREACHABLE,
  });

  window.addEventListener('message', (event) => {
    if (event.source !== window || event.origin !== ORIGIN) return;
    const data = event.data;
    if (!data || typeof data.type !== 'string' || !data.type.startsWith('ytlearn:')) return;
    let msg;
    if (data.type === 'ytlearn:ping') msg = { type: 'ytlearn:ping' };
    else if (data.type === 'ytlearn:capture') msg = { type: 'ytlearn:capture', videoId: typeof data.videoId === 'string' ? data.videoId : '' };
    else return;
    try {
      chrome.runtime.sendMessage(msg, (reply) => {
        if (chrome.runtime.lastError || !reply) {
          unreachable(msg.videoId);
          return;
        }
        post(reply);
      });
    } catch (e) {
      unreachable(msg.videoId);
    }
  });

  const wake = () => {
    if (document.visibilityState !== 'visible') return;
    try {
      chrome.runtime.sendMessage({ type: 'ytlearn:wake' }, () => void chrome.runtime.lastError);
    } catch (e) {
      clearInterval(timer); // the extension was reloaded: this copy is orphaned
    }
  };
  const timer = setInterval(wake, WAKE_EVERY_MS);
  document.addEventListener('visibilitychange', wake);

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === 'ytlearn:status') post(msg);
    return false;
  });
})();
