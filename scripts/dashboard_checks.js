// Only served in the isolated preview. No real credentials, clipboard, share app or API calls.
const mode = new URLSearchParams(location.search).get('test');
let copied = '', shared = '', reads = 0, fail = false;
const wait = ms => new Promise(done => setTimeout(done, ms));
const shipment = {awb: 'TEST-A', customer_name: 'Sample Customer', status: 'ndr', reason: 'ADDRESS_ISSUE',
  conversation_status: 'pending', phone: '', pincode: '123456'};
const detail = {shipment, timeline: [], conversation: {id: 'private-example', messages: [], language: 'en',
  status: 'pending', state: 'collect_address'}, chat_origin: mode === 'public' ? 'https://chat.example.invalid' : ''};
Object.defineProperty(navigator, 'clipboard', {value: {writeText: async url => {
  if (mode === 'denied') throw new Error('denied');
  copied = url;
}}});
Object.defineProperty(navigator, 'share', {value: async data => { shared = data.url; }});
window.fetch = async (path, options) => {
  const auth = new Headers(options.headers).get('Authorization');
  if (auth !== 'Bearer fixture') return Response.json({}, {status: 401});
  if (path === '/api/ops/session') return Response.json({authorized: true});
  if (path === '/api/ops/dashboard') return Response.json({rescued_percentage: 0, pending_conversations: 1});
  if (path === '/api/ops/shipments/TEST-A') return Response.json(detail);
  if (path.startsWith('/api/ops/shipments?')) {
    reads++;
    await wait(120);
    if (fail) return Response.json({error: 'Offline'}, {status: 503});
    return Response.json({items: [shipment], total: 1});
  }
  throw new Error('Unexpected route');
};
const get = selector => document.querySelector(selector);
const check = (ok, step) => { if (!ok) throw new Error(step); };
const click = async selector => {
  const el = get(selector);
  check(el && el.offsetWidth > 0 && !el.disabled, selector);
  el.scrollIntoView({block: 'nearest'});
  const box = el.getBoundingClientRect();
  check(el.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)), 'obscured ' + selector);
  el.click();
  await wait(30);
};
window.addEventListener('load', async () => {
  try {
    await wait(100);
    get('#ops-token').value = 'fixture';
    await click('.access-card button');
    await wait(200);
    await click('.top-avatar');
    check(get('.operator-options').innerText.includes('Queue updated'), 'timestamp');
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}));
    await wait(30);
    check(!get('.operator-options'), 'dismiss menu');
    await click(innerWidth > 1190 ? '.side-menu button' : '.top-avatar');
    await click('.operator-options button');
    await wait(200);
    check(get('.panel-heading').innerText.includes('Paused'), 'pause');
    const before = reads;
    await click('.queue-refresh');
    check(get('.queue-refresh').disabled && get('.queue-refresh .spinner'), 'spinner');
    await wait(200);
    check(reads === before + 1 && get('.toast').innerText.includes('Queue refreshed'), 'refresh');
    fail = true;
    await click('.queue-refresh');
    await wait(200);
    check(get('.error-banner').innerText.includes('refresh failed'), 'refresh error');
    fail = false;
    await click('.top-avatar');
    await click('.operator-options button');
    await wait(200);
    check(!get('.panel-heading').innerText.includes('Paused'), 'resume');
    await click('.shipment-row');
    await wait(100);
    await click('[aria-haspopup=dialog]');
    const url = (detail.chat_origin || location.origin) + '/chat/private-example';
    check(get('dialog[open] input').value === url, 'private URL');
    check(document.documentElement.scrollWidth <= innerWidth && get('dialog').scrollWidth <= get('dialog').clientWidth, 'overflow');
    await click('.link-actions button');
    if (mode === 'denied') {
      check(get('dialog input').selectionEnd === url.length && !copied, 'manual copy');
    } else check(copied === url, 'clipboard');
    if (mode === 'public') {
      await click('.link-actions .outline-button');
      check(shared === url, 'share');
    } else check(get('.local-warning') && !get('.link-actions .outline-button'), 'local warning');
    await click('.link-header button');
    if (innerWidth < 720) await click('.back-button');
    await click('.top-avatar');
    await click('.operator-options button:last-child');
    check(get('#ops-token') && !get('.shipment-row'), 'sign out');
    parent.document.title = 'PASS ' + innerWidth + 'px';
  } catch (error) { parent.document.title = 'FAIL ' + error.message; }
});
