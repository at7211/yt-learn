// The IFrame API may become ready before the app module runs; park the signal in a promise.
// (A file, not an inline script: the server's Content-Security-Policy allows no inline scripts.)
window.ytReady = new Promise((resolve) => { window.onYouTubeIframeAPIReady = resolve; });
