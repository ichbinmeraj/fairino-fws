// Sanding push: the card beside the sander on the Operate tab.
//
// The values belong to another program, for example a job page, which offers
// them to the gateway (fws/push_setting.py). This card keeps none of its own:
// it shows what that program says, and a change is shown as made only when
// that program has taken it. Without an offer the card is hidden.

import { esc } from './ui.js';

const PATH = '/api/v1/sanding/push-setting';
const say = (e) => {
  const d = e && e.body && e.body.detail;
  if (d && typeof d === 'object' && d.message) return d.message;
  return (e && e.message) || String(e);
};
const newton = (v) => `${Number(v.toFixed(3))} N`;

/** Every value a part can take, lowest first. */
export function pushChoices(part) {
  const n = Math.round((part.max - part.min) / part.step);
  return Array.from({ length: n + 1 },
    (_, i) => Number((part.min + i * part.step).toFixed(3)));
}

/** The small line under a part: its limits, and its last measured run. */
export function pushLine(part) {
  let line = `Standard ${newton(part.default)}, allowed ${
    Number(part.min.toFixed(3))} to ${newton(part.max)}.`;
  if (part.last_median != null) {
    const max = part.last_max != null
      ? `, highest ${newton(Number(part.last_max.toFixed(1)))}` : '';
    line += ` Last run: ${part.last_set != null
      ? `set ${newton(part.last_set)}, ` : ''}measured ${
      newton(Number(part.last_median.toFixed(1)))}${max}.`;
  }
  return line;
}

/** Ask for a change and wait for what the owner says to it. Returns
 * {taken, message}. */
export async function askForPush(api, values, wait) {
  const { id } = await api.post(`${PATH}/change`, { values });
  for (let i = 0; i < 40; i += 1) {
    await wait(500);
    const s = await api.get(PATH);
    if (s.answer && s.answer.id === id) return s.answer;
  }
  return { taken: false, message: 'No answer came. Look at the values before the next run.' };
}

/** Mount the card into `host` (a .panel). Returns {refresh}. */
export function pushCard(host, api, log, toast) {
  host.hidden = true;
  host.innerHTML = `
    <h2>Sanding pressure
      <span class="spacer"></span>
      <span class="small faint" id="pu-owner"></span></h2>
    <div id="pu-parts"></div>
    <div id="pu-why" class="small faint" style="margin-top:6px"></div>`;
  const $ = (s) => host.querySelector(s);
  let busy = false;
  let drawn = '';

  const change = async (part, value) => {
    busy = true;
    for (const x of host.querySelectorAll('select')) x.disabled = true;
    $('#pu-why').textContent = 'Asking the program that keeps the values…';
    const what = `${part.label}: ${newton(value)}`;
    try {
      const a = await askForPush(api, { [part.id]: value },
        (ms) => new Promise((r) => { setTimeout(r, ms); }));
      const text = a.taken ? `${what} from the next run on.`
        : `${what} was not set. ${a.message || ''}`;
      toast(text, a.taken ? 'ok' : 'err');
      log(`sanding push: ${text}`, a.taken ? 'ok' : 'err');
    } catch (e) {
      toast(say(e), 'err');
      log(`sanding push: ${say(e)}`, 'err');
    } finally {
      busy = false;
      drawn = ''; // show the owner's values again, taken or not
      refresh();
    }
  };

  const paint = (s) => {
    const offer = s.offer;
    host.hidden = !offer;
    if (!offer) { drawn = ''; return; }
    const key = JSON.stringify(offer);
    if (key === drawn) return; // an open list must not close under the finger
    drawn = key;
    $('#pu-owner').textContent = `kept by ${offer.owner}`;
    $('#pu-parts').innerHTML = offer.parts.map((p, i) => `
      <div class="field-row"><label for="pu-${i}" style="flex:1;white-space:normal"><b>${
  esc(p.label)}</b><br><span class="faint">${esc(pushLine(p))}</span></label>
        <select id="pu-${i}" data-cmd="1"${offer.locked ? ' data-blocked="1"' : ''}>${
  pushChoices(p).map((v) => `<option value="${v}"${
    Math.abs(v - p.value) < 1e-6 ? ' selected' : ''}>${esc(newton(v))}</option>`).join('')}</select></div>`).join('');
    $('#pu-why').textContent = offer.locked
      || 'Counts from the next run, for every job. Take control to change it, and give control back before a run.';
    offer.parts.forEach((p, i) => {
      $(`#pu-${i}`).onchange = (e) => change(p, Number(e.target.value));
    });
    document.dispatchEvent(new CustomEvent('fws-sync'));
  };

  async function refresh() {
    if (busy) return;
    try {
      const s = await api.get(PATH);
      if (!busy) paint(s);
    } catch {
      // Values that cannot be read are not shown as if they still held.
      host.hidden = true;
      drawn = '';
    }
  }

  setInterval(() => {
    if (host.closest('section')?.hidden || document.hidden) return;
    refresh();
  }, 3000);
  refresh();
  return { refresh };
}
