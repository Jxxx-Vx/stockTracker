/* One tracker tab. The server opens the page at start with ?launched; such a tab asks the other tracker tabs in
   this browser (a BroadcastChannel) whether one is already open, and closes itself if one answers. A browser
   lets a script close a tab whose history is a single page, which a freshly launched tab is. Tabs you open
   yourself are never closed: they only answer. */

const CHANNEL = 'stocktracker-tabs';
export const LAUNCH_PARAM = 'launched';
const ANSWER_WAIT_MS = 600;   // how long a launched tab waits for another tab to answer
const CLOSE_WAIT_MS = 300;    // after window.close(), how long before it counts as refused

/** Wire this tab in; `onDuplicate()` runs when a launched tab finds another open but the browser won't close it. */
export function singleTab({ onDuplicate }) {
  const launched = new URLSearchParams(location.search).has(LAUNCH_PARAM);
  if (launched) history.replaceState(history.state, '', location.pathname + location.hash);  // a reload is a normal tab
  if (!('BroadcastChannel' in window)) return;
  const channel = new BroadcastChannel(CHANNEL);
  let checking = launched;
  let answered = false;
  channel.onmessage = event => {
    if (event.data === 'hello' && !checking) channel.postMessage('here');
    else if (event.data === 'here' && checking) answered = true;
  };
  if (!launched) return;
  channel.postMessage('hello');
  setTimeout(() => {
    checking = false;
    if (!answered) return;
    window.close();
    setTimeout(onDuplicate, CLOSE_WAIT_MS);
  }, ANSWER_WAIT_MS);
}
